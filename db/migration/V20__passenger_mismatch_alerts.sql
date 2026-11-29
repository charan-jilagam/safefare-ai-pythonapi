/*
  Seed data only (no DDL). Idempotent.
  - Alarm type 100001 "Passenger Count Mismatch" (category 3 general / ROUTINE, severity 3). A local id far above the
    vendor's alarm ids (2..903), so the vendor alarm-type sync never overwrites it.
  - Sensor-vs-BMS mismatches (dbo.passenger_alerts, SENSOR_MISMATCH) are raised on the Alerts screen as platform
    alarms (dbo.alarms, source 2, vendor_alarm_id PAX-MISMATCH-<stop_id>). Not a driving-safety event: excluded from
    safety scores, safety analytics and trip alarm counts (AlertSql.NON_SAFETY_TYPES).
  - Backfill: mismatches recorded before this version get their alarm now.
*/
INSERT INTO dbo.alarm_types (id, code, label, category, default_severity, is_active)
SELECT 100001, 'passengerCountMismatch', 'Passenger Count Mismatch', 3, 3, 1
WHERE NOT EXISTS (SELECT 1 FROM dbo.alarm_types WHERE id = 100001);
GO

INSERT INTO dbo.alarms (tenant_id, device_id, alarm_type_id, vendor_alarm_id, alarm_time, severity, source, lat, lon,
                        address, media_status)
SELECT pa.tenant_id, pa.device_id, 100001, CONCAT('PAX-MISMATCH-', pa.stop_id), pa.stop_visit_time, 3, 2, s.lat, s.lon,
       LEFT(CONCAT(pa.stop_name, ': sensor ', pa.sensor_count, ', BMS ', pa.actual_count, ' (difference ',
                   CASE WHEN pa.difference > 0 THEN '+' ELSE '' END, pa.difference, ')'), 300),
       'NONE'
FROM dbo.passenger_alerts pa
JOIN dbo.stops s ON s.stop_id = pa.stop_id
WHERE pa.alert_type = 'SENSOR_MISMATCH'
  AND NOT EXISTS (SELECT 1 FROM dbo.alarms a
                  WHERE a.tenant_id = pa.tenant_id AND a.vendor_alarm_id = CONCAT('PAX-MISMATCH-', pa.stop_id)
                    AND a.alarm_time = pa.stop_visit_time);
GO
