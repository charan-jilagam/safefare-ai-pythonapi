/*
  One-off correction of vendor (GPSTrackTech) times stored in the wrong time frame.

  WHY
  The vendor sends and expects IST wall times. Processes that ran with fleet.vendor.time-zone = UTC stored every
  vendor time 5h30m late (frame +330 min); an early run with a UTC+8 zone stored them 2h30m early (frame -150).
  Processes with Asia/Kolkata stored them correctly (frame 0). Several processes wrote to this database, sometimes
  at the same time (one polling realtime, another alarms), so the frame is decided per row, never assumed.

  HOW A ROW'S FRAME IS DECIDED (first rule that decides wins)
   A. Realtime positions (is_backfill = 0) are stored seconds after they happen, and received_at is the database
      clock, so device_time - received_at is about +330, 0 or -150 minutes: that is the row's frame. These rows,
      moved to their corrected time, are the ANCHORS: where the vehicle really was at a given UTC time.
   B. Copies: the same record stored by processes in different frames (positions: same place; alarms: same
      vendor_alarm_id; trips: same start) sit exactly 330 / 480 / 150 minutes apart, which fixes both frames.
   C. Anchor match (positions, alarms, trip starts): of the three candidate frames, the one where an anchor puts the
      vehicle at the record's place (within ~300 m) within 60 s of the corrected time - if exactly one does.
      Driving periods: the one where an anchor shows the vehicle moving in the first 3 minutes.
   D. Writing process: the frame of the realtime positions stored within @window_min minutes of the row's write time
      (synced_at / created_at / ingested_at), when exactly one frame was in use then. Only a fallback: an alarm poll
      in one frame can run beside a realtime poll in another.
   E. Otherwise unknown: the row is left unchanged and counted in the report.

  WHAT IS CHANGED (devices with vendor_vehicle_id only)
   - dbo.device_positions.device_time
   - dbo.alarms.alarm_time / ended_at, and alarm_media / alarm_actions .alarm_time (FK columns)
   - dbo.trips.start_time / end_time and dbo.trip_stops; trips.alarm_count is recounted
   - dbo.device_activity_periods.start_time / end_time
   - dbo.device_video_files.begin_time / end_time
  After the shift, copies of the same record land on the same time: one is kept, the others are deleted. Alarms: the
  copy with handling history / notifications is kept; actions and notifications of deleted copies are moved to it,
  their media rows (the same vendor links) are deleted with them.

  NOT CHANGED: device_latest_state (the next realtime poll rewrites it), received_at / ingested_at / created_at
  (database clocks, already correct), stops / BMS / passenger alerts (recalculate via POST
  /devices/{id}/stops/recalculate afterwards), device_mileage_reports (calendar days), devices.

  HOW TO RUN
   1. Stop EVERY application instance that writes to this database (server and local runs).
   2. Run as is: @apply = 0 only reads (temp tables) and prints what would change.
   3. Optional: @apply = 2 performs every write and rolls back, to prove it runs without constraint errors.
   4. Review the report, then set @apply = 1 and run again. Everything runs in one transaction; any error rolls
      back all of it. dbo.data_fixes records the run; a second @apply = 1 run is refused.
   5. Start the application with FLEET_VENDOR_TIME_ZONE=Asia/Kolkata (or unset).
  sqlcmd: sqlcmd -S host,1433 -d Safe-Fare -U user -P *** -C -I -i scripts\fix_vendor_time_frames.sql
*/
-- Required by the filtered / indexed objects touched here (sqlcmd defaults QUOTED_IDENTIFIER to OFF).
SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO
SET NOCOUNT ON;
SET XACT_ABORT ON;

DECLARE @apply tinyint = 0;        -- 0 = preview only, 2 = rehearsal (all writes, then ROLLBACK), 1 = write
DECLARE @window_min int = 10;      -- rule D: minutes around a row's write time
DECLARE @fix_name varchar(100) = 'vendor-time-frames-2026-11';

IF @apply = 1 AND OBJECT_ID('dbo.data_fixes') IS NOT NULL
BEGIN
    DECLARE @done int;
    EXEC sp_executesql N'SELECT @d = COUNT(*) FROM dbo.data_fixes WHERE fix_name = @f',
         N'@d int OUTPUT, @f varchar(100)', @d = @done OUTPUT, @f = @fix_name;
    IF @done > 0
    BEGIN
        RAISERROR('%s was already applied (dbo.data_fixes). Nothing done.', 16, 1, @fix_name);
        RETURN;
    END;
END;

PRINT CONCAT('Mode: ', CASE @apply WHEN 1 THEN 'APPLY' WHEN 2 THEN 'REHEARSAL (rolled back)' ELSE 'PREVIEW (read only)' END);

-- candidate frames and the deltas between copies: a copy delta minutes later is in frame later_frame,
-- the earlier one in frame earlier_frame
IF OBJECT_ID('tempdb..#copy') IS NOT NULL DROP TABLE #copy;
CREATE TABLE #copy (delta int, earlier_frame int, later_frame int);
INSERT INTO #copy VALUES (330, 0, 330), (480, -150, 330), (150, -150, 0);
IF OBJECT_ID('tempdb..#cand') IS NOT NULL DROP TABLE #cand;
CREATE TABLE #cand (f int);
INSERT INTO #cand VALUES (330), (0), (-150);

-- ======================================================================================================
-- 0. Vendor devices, realtime frame bands per minute (rule D) and anchors (rule A)
-- ======================================================================================================
IF OBJECT_ID('tempdb..#dev') IS NOT NULL DROP TABLE #dev;
SELECT id AS device_id INTO #dev FROM dbo.devices WHERE vendor_vehicle_id IS NOT NULL;

IF OBJECT_ID('tempdb..#pos') IS NOT NULL DROP TABLE #pos;
SELECT p.device_id, p.device_time, p.received_at, p.lat, p.lon, p.speed_kmh,
       CASE WHEN p.is_backfill = 0 AND DATEDIFF(MINUTE, p.received_at, p.device_time) BETWEEN 300 AND 345 THEN 330
            WHEN p.is_backfill = 0 AND DATEDIFF(MINUTE, p.received_at, p.device_time) BETWEEN -20 AND 5 THEN 0
            WHEN p.is_backfill = 0 AND DATEDIFF(MINUTE, p.received_at, p.device_time) BETWEEN -170 AND -140 THEN -150
       END AS frame,
       CAST(NULL AS varchar(10)) AS how
INTO #pos
FROM dbo.device_positions p JOIN #dev d ON d.device_id = p.device_id;
UPDATE #pos SET how = 'realtime' WHERE frame IS NOT NULL;
CREATE UNIQUE CLUSTERED INDEX ix_pos ON #pos (device_id, device_time);

IF OBJECT_ID('tempdb..#bands') IS NOT NULL DROP TABLE #bands;
SELECT DATEADD(MINUTE, DATEDIFF(MINUTE, 0, received_at), 0) AS m,
       MAX(CASE WHEN frame = 330 THEN 1 ELSE 0 END) AS f330, MAX(CASE WHEN frame = 0 THEN 1 ELSE 0 END) AS f0,
       MAX(CASE WHEN frame = -150 THEN 1 ELSE 0 END) AS fm150
INTO #bands FROM #pos WHERE how = 'realtime' GROUP BY DATEADD(MINUTE, DATEDIFF(MINUTE, 0, received_at), 0);
CREATE CLUSTERED INDEX ix_bands ON #bands (m);

IF OBJECT_ID('tempdb..#anchor') IS NOT NULL DROP TABLE #anchor;
SELECT device_id, DATEADD(MINUTE, -frame, device_time) AS real_time, lat, lon, speed_kmh
INTO #anchor FROM #pos WHERE how = 'realtime';
CREATE CLUSTERED INDEX ix_anchor ON #anchor (device_id, real_time);

-- ======================================================================================================
-- 1. Positions: A (above), B twins, C anchors, D process
-- ======================================================================================================
UPDATE x SET frame = CASE WHEN EXISTS (SELECT 1 FROM #pos y WHERE y.device_id = x.device_id AND y.lat = x.lat AND y.lon = x.lon
                                          AND y.device_time = DATEADD(MINUTE, c.delta, x.device_time))
                          THEN c.earlier_frame ELSE c.later_frame END, how = 'copies'
FROM #pos x
CROSS APPLY (SELECT TOP 1 c.* FROM #copy c
             WHERE EXISTS (SELECT 1 FROM #pos y WHERE y.device_id = x.device_id AND y.lat = x.lat AND y.lon = x.lon
                             AND y.device_time IN (DATEADD(MINUTE, c.delta, x.device_time), DATEADD(MINUTE, -c.delta, x.device_time)))
             ORDER BY c.delta) c
WHERE x.frame IS NULL;

UPDATE x SET frame = m.f, how = 'anchor'
FROM #pos x
CROSS APPLY (SELECT MIN(c.f) AS f, COUNT(*) AS n FROM #cand c
             WHERE EXISTS (SELECT 1 FROM #anchor k WHERE k.device_id = x.device_id
                             AND k.real_time BETWEEN DATEADD(SECOND, -60, DATEADD(MINUTE, -c.f, x.device_time))
                                                 AND DATEADD(SECOND, 60, DATEADD(MINUTE, -c.f, x.device_time))
                             AND ABS(k.lat - x.lat) < 0.003 AND ABS(k.lon - x.lon) < 0.003)) m
WHERE x.frame IS NULL AND m.n = 1;

UPDATE x SET frame = CASE WHEN b.f330 = 1 AND b.f0 = 0 AND b.fm150 = 0 THEN 330
                          WHEN b.f0 = 1 AND b.f330 = 0 AND b.fm150 = 0 THEN 0
                          WHEN b.fm150 = 1 AND b.f330 = 0 AND b.f0 = 0 THEN -150 END, how = 'process'
FROM #pos x
CROSS APPLY (SELECT MAX(f330) f330, MAX(f0) f0, MAX(fm150) fm150 FROM #bands
             WHERE m BETWEEN DATEADD(MINUTE, -@window_min, x.received_at) AND DATEADD(MINUTE, @window_min, x.received_at)) b
WHERE x.frame IS NULL;
UPDATE #pos SET how = 'unknown' WHERE frame IS NULL;

ALTER TABLE #pos ADD final_time datetime2(3), keep_rank int;
UPDATE #pos SET final_time = DATEADD(MINUTE, -COALESCE(frame, 0), device_time);
-- one row per (device, final time): unchanged rows first, then +330, -150, unknown
WITH r AS (SELECT keep_rank, ROW_NUMBER() OVER (PARTITION BY device_id, final_time
                ORDER BY CASE frame WHEN 0 THEN 0 WHEN 330 THEN 1 WHEN -150 THEN 2 ELSE 3 END, device_time) AS rn FROM #pos)
UPDATE r SET keep_rank = rn;

PRINT '--- positions';
SELECT COALESCE(CAST(frame AS varchar(5)), '-') AS frame, how, COUNT(*) AS n_rows,
       SUM(CASE WHEN keep_rank > 1 THEN 1 ELSE 0 END) AS duplicates_deleted,
       SUM(CASE WHEN keep_rank = 1 AND COALESCE(frame, 0) <> 0 THEN 1 ELSE 0 END) AS shifted
FROM #pos GROUP BY frame, how ORDER BY 2, 1;

-- ======================================================================================================
-- 2. Alarms: B copies, C anchors, D process
-- ======================================================================================================
IF OBJECT_ID('tempdb..#al') IS NOT NULL DROP TABLE #al;
SELECT a.id, a.tenant_id, a.device_id, a.vendor_alarm_id, a.alarm_time, a.ingested_at, a.lat, a.lon,
       CAST(NULL AS int) AS frame, CAST(NULL AS varchar(10)) AS how,
       (SELECT COUNT(*) FROM dbo.alarm_actions x WHERE x.alarm_id = a.id) AS n_actions,
       (SELECT COUNT(*) FROM dbo.notifications n WHERE n.ref_type = 'ALARM' AND TRY_CONVERT(bigint, n.ref_id) = a.id) AS n_notifications,
       CASE WHEN a.handling_status <> 'NEW' THEN 1 ELSE 0 END AS handled
INTO #al
FROM dbo.alarms a JOIN #dev d ON d.device_id = a.device_id;
CREATE UNIQUE CLUSTERED INDEX ix_al ON #al (id);

UPDATE x SET frame = CASE WHEN EXISTS (SELECT 1 FROM #al y WHERE y.tenant_id = x.tenant_id AND y.vendor_alarm_id = x.vendor_alarm_id
                                          AND y.alarm_time = DATEADD(MINUTE, c.delta, x.alarm_time))
                          THEN c.earlier_frame ELSE c.later_frame END, how = 'copies'
FROM #al x
CROSS APPLY (SELECT TOP 1 c.* FROM #copy c
             WHERE EXISTS (SELECT 1 FROM #al y WHERE y.tenant_id = x.tenant_id AND y.vendor_alarm_id = x.vendor_alarm_id
                             AND y.alarm_time IN (DATEADD(MINUTE, c.delta, x.alarm_time), DATEADD(MINUTE, -c.delta, x.alarm_time)))
             ORDER BY c.delta) c;

UPDATE x SET frame = m.f, how = 'anchor'
FROM #al x
CROSS APPLY (SELECT MIN(c.f) AS f, COUNT(*) AS n FROM #cand c
             WHERE EXISTS (SELECT 1 FROM #anchor k WHERE k.device_id = x.device_id
                             AND k.real_time BETWEEN DATEADD(SECOND, -60, DATEADD(MINUTE, -c.f, x.alarm_time))
                                                 AND DATEADD(SECOND, 60, DATEADD(MINUTE, -c.f, x.alarm_time))
                             AND ABS(k.lat - x.lat) < 0.003 AND ABS(k.lon - x.lon) < 0.003)) m
WHERE x.frame IS NULL AND x.lat IS NOT NULL AND m.n = 1;

UPDATE x SET frame = CASE WHEN b.f330 = 1 AND b.f0 = 0 AND b.fm150 = 0 THEN 330
                          WHEN b.f0 = 1 AND b.f330 = 0 AND b.fm150 = 0 THEN 0
                          WHEN b.fm150 = 1 AND b.f330 = 0 AND b.f0 = 0 THEN -150 END, how = 'process'
FROM #al x
CROSS APPLY (SELECT MAX(f330) f330, MAX(f0) f0, MAX(fm150) fm150 FROM #bands
             WHERE m BETWEEN DATEADD(MINUTE, -@window_min, x.ingested_at) AND DATEADD(MINUTE, @window_min, x.ingested_at)) b
WHERE x.frame IS NULL;
UPDATE #al SET how = 'unknown' WHERE frame IS NULL;

ALTER TABLE #al ADD final_time datetime2(3), keeper_id bigint;
UPDATE #al SET final_time = DATEADD(MINUTE, -COALESCE(frame, 0), alarm_time);
WITH r AS (SELECT keeper_id, FIRST_VALUE(id) OVER (PARTITION BY tenant_id, vendor_alarm_id, final_time
                ORDER BY n_actions DESC, handled DESC, n_notifications DESC,
                         CASE frame WHEN 0 THEN 0 WHEN 330 THEN 1 WHEN -150 THEN 2 ELSE 3 END, id) AS k FROM #al)
UPDATE r SET keeper_id = k;

PRINT '--- alarms';
SELECT COALESCE(CAST(frame AS varchar(5)), '-') AS frame, how, COUNT(*) AS n_rows,
       SUM(CASE WHEN keeper_id <> id THEN 1 ELSE 0 END) AS duplicates_deleted,
       SUM(CASE WHEN keeper_id = id AND COALESCE(frame, 0) <> 0 THEN 1 ELSE 0 END) AS shifted
FROM #al GROUP BY frame, how ORDER BY 2, 1;
PRINT '--- checks: copies of one vendor alarm left on different times (should be 0); kept alarms confirmed by an anchor';
SELECT (SELECT COUNT(*) FROM (SELECT 1 x FROM #al GROUP BY tenant_id, vendor_alarm_id HAVING COUNT(DISTINCT final_time) > 1) g)
           AS alarms_with_split_copies,
       (SELECT COUNT(*) FROM #al x WHERE x.keeper_id = x.id AND x.lat IS NOT NULL) AS kept_with_location,
       (SELECT COUNT(*) FROM #al x WHERE x.keeper_id = x.id AND x.lat IS NOT NULL AND EXISTS (
            SELECT 1 FROM #anchor k WHERE k.device_id = x.device_id
              AND k.real_time BETWEEN DATEADD(SECOND, -60, x.final_time) AND DATEADD(SECOND, 60, x.final_time)
              AND ABS(k.lat - x.lat) < 0.003 AND ABS(k.lon - x.lon) < 0.003)) AS kept_confirmed_by_anchor,
       (SELECT COUNT(*) FROM #al x WHERE x.keeper_id = x.id AND x.lat IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM #anchor k WHERE k.device_id = x.device_id
              AND k.real_time BETWEEN DATEADD(SECOND, -60, x.final_time) AND DATEADD(SECOND, 60, x.final_time)
              AND ABS(k.lat - x.lat) < 0.003 AND ABS(k.lon - x.lon) < 0.003)
          AND EXISTS (SELECT 1 FROM #anchor k WHERE k.device_id = x.device_id
              AND k.real_time BETWEEN DATEADD(SECOND, -60, x.final_time) AND DATEADD(SECOND, 60, x.final_time)))
           AS kept_contradicted_by_anchor;

-- ======================================================================================================
-- 3. Trips (B copies, C anchor at the start point, D process), report periods and video files (C / D)
-- ======================================================================================================
IF OBJECT_ID('tempdb..#trip') IS NOT NULL DROP TABLE #trip;
SELECT t.id, t.device_id, t.start_time, t.start_lat, t.start_lon, t.created_at,
       CAST(NULL AS int) AS frame, CAST(NULL AS varchar(10)) AS how
INTO #trip FROM dbo.trips t JOIN #dev d ON d.device_id = t.device_id;

UPDATE x SET frame = CASE WHEN EXISTS (SELECT 1 FROM #trip y WHERE y.device_id = x.device_id AND y.id <> x.id
                                          AND ABS(DATEDIFF(SECOND, DATEADD(MINUTE, c.delta, x.start_time), y.start_time)) <= 120)
                          THEN c.earlier_frame ELSE c.later_frame END, how = 'copies'
FROM #trip x
CROSS APPLY (SELECT TOP 1 c.* FROM #copy c
             WHERE EXISTS (SELECT 1 FROM #trip y WHERE y.device_id = x.device_id AND y.id <> x.id
                             AND (ABS(DATEDIFF(SECOND, DATEADD(MINUTE, c.delta, x.start_time), y.start_time)) <= 120
                               OR ABS(DATEDIFF(SECOND, DATEADD(MINUTE, -c.delta, x.start_time), y.start_time)) <= 120))
             ORDER BY c.delta) c;

UPDATE x SET frame = m.f, how = 'anchor'
FROM #trip x
CROSS APPLY (SELECT MIN(c.f) AS f, COUNT(*) AS n FROM #cand c
             WHERE EXISTS (SELECT 1 FROM #anchor k WHERE k.device_id = x.device_id
                             AND k.real_time BETWEEN DATEADD(SECOND, -120, DATEADD(MINUTE, -c.f, x.start_time))
                                                 AND DATEADD(SECOND, 120, DATEADD(MINUTE, -c.f, x.start_time))
                             AND ABS(k.lat - x.start_lat) < 0.003 AND ABS(k.lon - x.start_lon) < 0.003)) m
WHERE x.frame IS NULL AND x.start_lat IS NOT NULL AND m.n = 1;

UPDATE x SET frame = CASE WHEN b.f330 = 1 AND b.f0 = 0 AND b.fm150 = 0 THEN 330
                          WHEN b.f0 = 1 AND b.f330 = 0 AND b.fm150 = 0 THEN 0
                          WHEN b.fm150 = 1 AND b.f330 = 0 AND b.f0 = 0 THEN -150 END, how = 'process'
FROM #trip x
CROSS APPLY (SELECT MAX(f330) f330, MAX(f0) f0, MAX(fm150) fm150 FROM #bands
             WHERE m BETWEEN DATEADD(MINUTE, -@window_min, x.created_at) AND DATEADD(MINUTE, @window_min, x.created_at)) b
WHERE x.frame IS NULL;
UPDATE #trip SET how = 'unknown' WHERE frame IS NULL;

ALTER TABLE #trip ADD final_start datetime2(3), keep_rank int;
UPDATE #trip SET final_start = DATEADD(MINUTE, -COALESCE(frame, 0), start_time);
-- the same journey stored in two frames starts within 2 minutes of itself after the fix: keep one
UPDATE a SET keep_rank = 1 + (SELECT COUNT(*) FROM #trip b WHERE b.device_id = a.device_id AND b.id <> a.id
                     AND ABS(DATEDIFF(SECOND, b.final_start, a.final_start)) <= 120
                     AND (CASE b.frame WHEN 0 THEN 0 WHEN 330 THEN 1 WHEN -150 THEN 2 ELSE 3 END * 1000000000.0 + b.id)
                       < (CASE a.frame WHEN 0 THEN 0 WHEN 330 THEN 1 WHEN -150 THEN 2 ELSE 3 END * 1000000000.0 + a.id))
FROM #trip a;

IF OBJECT_ID('tempdb..#act') IS NOT NULL DROP TABLE #act;
SELECT a.id, a.device_id, a.kind, a.start_time, a.synced_at, CAST(NULL AS int) AS frame, CAST(NULL AS varchar(10)) AS how
INTO #act FROM dbo.device_activity_periods a JOIN #dev d ON d.device_id = a.device_id;
-- a driving period starts with movement: the one candidate frame where an anchor shows it
UPDATE x SET frame = m.f, how = 'anchor'
FROM #act x
CROSS APPLY (SELECT MIN(c.f) AS f, COUNT(*) AS n FROM #cand c
             WHERE EXISTS (SELECT 1 FROM #anchor k WHERE k.device_id = x.device_id AND k.speed_kmh > 5
                             AND k.real_time BETWEEN DATEADD(MINUTE, -c.f, x.start_time)
                                                 AND DATEADD(MINUTE, 3, DATEADD(MINUTE, -c.f, x.start_time)))) m
WHERE x.kind = 'DRIVING' AND m.n = 1;
UPDATE x SET frame = CASE WHEN b.f330 = 1 AND b.f0 = 0 AND b.fm150 = 0 THEN 330
                          WHEN b.f0 = 1 AND b.f330 = 0 AND b.fm150 = 0 THEN 0
                          WHEN b.fm150 = 1 AND b.f330 = 0 AND b.f0 = 0 THEN -150 END, how = 'process'
FROM #act x
CROSS APPLY (SELECT MAX(f330) f330, MAX(f0) f0, MAX(fm150) fm150 FROM #bands
             WHERE m BETWEEN DATEADD(MINUTE, -@window_min, x.synced_at) AND DATEADD(MINUTE, @window_min, x.synced_at)) b
WHERE x.frame IS NULL;
UPDATE #act SET how = 'unknown' WHERE frame IS NULL;
ALTER TABLE #act ADD final_start datetime2(3), keep_rank int;
UPDATE #act SET final_start = DATEADD(MINUTE, -COALESCE(frame, 0), start_time);
WITH r AS (SELECT keep_rank, ROW_NUMBER() OVER (PARTITION BY device_id, kind, final_start
                ORDER BY CASE frame WHEN 0 THEN 0 WHEN 330 THEN 1 WHEN -150 THEN 2 ELSE 3 END, id) rn FROM #act)
UPDATE r SET keep_rank = rn;

IF OBJECT_ID('tempdb..#vid') IS NOT NULL DROP TABLE #vid;
SELECT v.id, v.device_id, v.channel, v.data_type, v.stream_type, v.begin_time, v.end_time, v.synced_at,
       CAST(NULL AS int) AS frame, CAST(NULL AS varchar(10)) AS how
INTO #vid FROM dbo.device_video_files v JOIN #dev d ON d.device_id = v.device_id;
UPDATE x SET frame = CASE WHEN b.f330 = 1 AND b.f0 = 0 AND b.fm150 = 0 THEN 330
                          WHEN b.f0 = 1 AND b.f330 = 0 AND b.fm150 = 0 THEN 0
                          WHEN b.fm150 = 1 AND b.f330 = 0 AND b.f0 = 0 THEN -150 END, how = 'process'
FROM #vid x
CROSS APPLY (SELECT MAX(f330) f330, MAX(f0) f0, MAX(fm150) fm150 FROM #bands
             WHERE m BETWEEN DATEADD(MINUTE, -@window_min, x.synced_at) AND DATEADD(MINUTE, @window_min, x.synced_at)) b;
UPDATE #vid SET how = 'unknown' WHERE frame IS NULL;
ALTER TABLE #vid ADD final_begin datetime2(3), final_end datetime2(3), keep_rank int;
UPDATE #vid SET final_begin = DATEADD(MINUTE, -COALESCE(frame, 0), begin_time),
                final_end = DATEADD(MINUTE, -COALESCE(frame, 0), end_time);
WITH r AS (SELECT keep_rank, ROW_NUMBER() OVER (PARTITION BY device_id, channel, final_begin, final_end, data_type, stream_type
                ORDER BY CASE frame WHEN 0 THEN 0 WHEN 330 THEN 1 WHEN -150 THEN 2 ELSE 3 END, id) rn FROM #vid)
UPDATE r SET keep_rank = rn;

PRINT '--- trips / activity periods / video files';
SELECT 'trips' AS tbl, COALESCE(CAST(frame AS varchar(5)), '-') AS frame, how, COUNT(*) AS n_rows,
       SUM(CASE WHEN keep_rank > 1 THEN 1 ELSE 0 END) AS duplicates_deleted,
       SUM(CASE WHEN keep_rank = 1 AND COALESCE(frame, 0) <> 0 THEN 1 ELSE 0 END) AS shifted
FROM #trip GROUP BY frame, how
UNION ALL
SELECT 'activity_periods', COALESCE(CAST(frame AS varchar(5)), '-'), how, COUNT(*),
       SUM(CASE WHEN keep_rank > 1 THEN 1 ELSE 0 END), SUM(CASE WHEN keep_rank = 1 AND COALESCE(frame, 0) <> 0 THEN 1 ELSE 0 END)
FROM #act GROUP BY frame, how
UNION ALL
SELECT 'video_files', COALESCE(CAST(frame AS varchar(5)), '-'), how, COUNT(*),
       SUM(CASE WHEN keep_rank > 1 THEN 1 ELSE 0 END), SUM(CASE WHEN keep_rank = 1 AND COALESCE(frame, 0) <> 0 THEN 1 ELSE 0 END)
FROM #vid GROUP BY frame, how
ORDER BY 1, 3, 2;

IF @apply = 0
BEGIN
    PRINT 'PREVIEW only: nothing was changed. Set @apply = 1 to write.';
    RETURN;
END;

-- ======================================================================================================
-- 4. Apply (one transaction)
-- ======================================================================================================
BEGIN TRANSACTION;

-- positions: drop duplicates, then shift (two steps keep the primary key unique at every statement end)
DELETE p FROM dbo.device_positions p
JOIN #pos x ON x.device_id = p.device_id AND x.device_time = p.device_time WHERE x.keep_rank > 1;
PRINT CONCAT('positions deleted (duplicates): ', @@ROWCOUNT);
UPDATE p SET device_time = x.final_time FROM dbo.device_positions p
JOIN #pos x ON x.device_id = p.device_id AND x.device_time = p.device_time
WHERE x.keep_rank = 1 AND COALESCE(x.frame, 0) <> 0;
PRINT CONCAT('positions shifted: ', @@ROWCOUNT);

-- alarms: move handling history and notifications of duplicate copies to the kept copy, delete the copies
ALTER TABLE dbo.alarm_actions NOCHECK CONSTRAINT fk_alarm_actions_alarm;
ALTER TABLE dbo.alarm_media NOCHECK CONSTRAINT fk_alarm_media_alarm;

UPDATE x SET alarm_id = a.keeper_id FROM dbo.alarm_actions x JOIN #al a ON a.id = x.alarm_id WHERE a.keeper_id <> a.id;
UPDATE n SET ref_id = CAST(a.keeper_id AS varchar(40)) FROM dbo.notifications n
JOIN #al a ON a.id = TRY_CONVERT(bigint, n.ref_id) WHERE n.ref_type = 'ALARM' AND a.keeper_id <> a.id;
DELETE m FROM dbo.alarm_media m JOIN #al a ON a.id = m.alarm_id WHERE a.keeper_id <> a.id;
DELETE al FROM dbo.alarms al JOIN #al a ON a.id = al.id WHERE a.keeper_id <> a.id;
PRINT CONCAT('alarm copies deleted: ', @@ROWCOUNT);

UPDATE al SET alarm_time = a.final_time, ended_at = DATEADD(MINUTE, -a.frame, al.ended_at)
FROM dbo.alarms al JOIN #al a ON a.id = al.id WHERE a.keeper_id = a.id AND COALESCE(a.frame, 0) <> 0;
PRINT CONCAT('alarms shifted: ', @@ROWCOUNT);
-- child rows follow their alarm (including the actions moved above)
UPDATE x SET alarm_time = al.alarm_time FROM dbo.alarm_actions x JOIN dbo.alarms al ON al.id = x.alarm_id
WHERE x.alarm_time <> al.alarm_time;
UPDATE m SET alarm_time = al.alarm_time FROM dbo.alarm_media m JOIN dbo.alarms al ON al.id = m.alarm_id
WHERE m.alarm_time <> al.alarm_time;

ALTER TABLE dbo.alarm_actions WITH CHECK CHECK CONSTRAINT fk_alarm_actions_alarm;
ALTER TABLE dbo.alarm_media WITH CHECK CHECK CONSTRAINT fk_alarm_media_alarm;

-- trips (their stops cascade on delete): duplicate copies first, then the shift
DELETE t FROM dbo.trips t JOIN #trip x ON x.id = t.id WHERE x.keep_rank > 1;
PRINT CONCAT('trips deleted (duplicates): ', @@ROWCOUNT);
UPDATE t SET start_time = DATEADD(MINUTE, -x.frame, t.start_time), end_time = DATEADD(MINUTE, -x.frame, t.end_time)
FROM dbo.trips t JOIN #trip x ON x.id = t.id WHERE x.keep_rank = 1 AND COALESCE(x.frame, 0) <> 0;
PRINT CONCAT('trips shifted: ', @@ROWCOUNT);
UPDATE s SET start_time = DATEADD(MINUTE, -x.frame, s.start_time), end_time = DATEADD(MINUTE, -x.frame, s.end_time)
FROM dbo.trip_stops s JOIN #trip x ON x.id = s.trip_id WHERE x.keep_rank = 1 AND COALESCE(x.frame, 0) <> 0;

DELETE a FROM dbo.device_activity_periods a JOIN #act x ON x.id = a.id WHERE x.keep_rank > 1;
UPDATE a SET start_time = x.final_start, end_time = DATEADD(MINUTE, -x.frame, a.end_time)
FROM dbo.device_activity_periods a JOIN #act x ON x.id = a.id WHERE x.keep_rank = 1 AND COALESCE(x.frame, 0) <> 0;
PRINT CONCAT('activity periods shifted: ', @@ROWCOUNT);

DELETE v FROM dbo.device_video_files v JOIN #vid x ON x.id = v.id WHERE x.keep_rank > 1;
UPDATE v SET begin_time = x.final_begin, end_time = x.final_end
FROM dbo.device_video_files v JOIN #vid x ON x.id = v.id WHERE x.keep_rank = 1 AND COALESCE(x.frame, 0) <> 0;
PRINT CONCAT('video files shifted: ', @@ROWCOUNT);

-- trips: alarm counts follow the corrected alarm times (safety alarms only, as TripBuilder counts them)
UPDATE t SET alarm_count = (SELECT CASE WHEN COUNT(*) > 32767 THEN 32767 ELSE COUNT(*) END FROM dbo.alarms a
                            WHERE a.tenant_id = t.tenant_id AND a.device_id = t.device_id AND a.alarm_time >= t.start_time
                              AND a.alarm_time <= COALESCE(t.end_time, SYSUTCDATETIME()) AND a.alarm_type_id NOT IN (100001))
FROM dbo.trips t JOIN #dev d ON d.device_id = t.device_id;

IF @apply = 2
BEGIN
    ROLLBACK TRANSACTION;
    PRINT 'REHEARSAL finished without errors and was rolled back: nothing changed. Set @apply = 1 to write.';
    RETURN;
END;

IF OBJECT_ID('dbo.data_fixes') IS NULL
    EXEC (N'CREATE TABLE dbo.data_fixes (fix_name varchar(100) NOT NULL CONSTRAINT pk_data_fixes PRIMARY KEY,
                                         applied_at datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(), note nvarchar(500))');
EXEC sp_executesql N'INSERT INTO dbo.data_fixes (fix_name, note) VALUES (@f, N''Vendor times moved to UTC (frames +330 / -150)'')',
     N'@f varchar(100)', @f = @fix_name;

COMMIT TRANSACTION;
PRINT 'APPLIED.';
