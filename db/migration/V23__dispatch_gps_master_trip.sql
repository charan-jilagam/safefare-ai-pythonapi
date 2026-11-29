/*
  Dispatch Master Trip with GPS-based automatic start / completion. Additive only: nullable columns on existing
  tables, no new tables, no existing column or constraint changed.

  dbo.dispatches (the dispatch row is the Master Trip; its id is the master trip id)
    origin_lat / origin_lon / origin_radius_m                 origin point and zone radius (NULL radius = default)
    destination_lat / destination_lon / destination_radius_m  destination point and zone radius
    driver_started_at / system_started_at                     driver pressed Start / GPS detected departure
    driver_completed_at / system_completed_at                 driver pressed Complete / GPS detected arrival
    start_method / completion_method                          MANUAL or GPS_AUTO: what moved the status
    gps_status / gps_checked_at                               GPS detection progress / last evaluation
  started_at / completed_at keep their meaning: the first start / completion, whichever source it came from.

  dbo.trips
    dispatch_id   the dispatch (master trip) a GPS trip belongs to. Written only by the dispatch GPS job;
                  TripBuilder never writes or reads it, so GPS trip generation is unchanged.
*/

ALTER TABLE dbo.dispatches ADD
    origin_lat            float        NULL,
    origin_lon            float        NULL,
    origin_radius_m       int          NULL,
    destination_lat       float        NULL,
    destination_lon       float        NULL,
    destination_radius_m  int          NULL,
    driver_started_at     datetime2(3) NULL,
    system_started_at     datetime2(3) NULL,
    driver_completed_at   datetime2(3) NULL,
    system_completed_at   datetime2(3) NULL,
    start_method          varchar(10)  NULL,
    completion_method     varchar(10)  NULL,
    gps_status            varchar(20)  NULL,
    gps_checked_at        datetime2(3) NULL;
GO

ALTER TABLE dbo.dispatches ADD
    CONSTRAINT ck_dispatches_start_method CHECK (start_method IS NULL OR start_method IN ('MANUAL','GPS_AUTO')),
    CONSTRAINT ck_dispatches_completion_method CHECK (completion_method IS NULL OR completion_method IN ('MANUAL','GPS_AUTO')),
    CONSTRAINT ck_dispatches_gps_status CHECK (gps_status IS NULL OR gps_status IN
        ('PENDING','AT_ORIGIN','DEPARTED','ARRIVING','ARRIVED','NOT_REACHED','NO_LOCATION')),
    CONSTRAINT ck_dispatches_origin_point CHECK ((origin_lat IS NULL AND origin_lon IS NULL)
        OR (origin_lat BETWEEN -90 AND 90 AND origin_lon BETWEEN -180 AND 180)),
    CONSTRAINT ck_dispatches_dest_point CHECK ((destination_lat IS NULL AND destination_lon IS NULL)
        OR (destination_lat BETWEEN -90 AND 90 AND destination_lon BETWEEN -180 AND 180)),
    CONSTRAINT ck_dispatches_origin_radius CHECK (origin_radius_m IS NULL OR origin_radius_m BETWEEN 20 AND 5000),
    CONSTRAINT ck_dispatches_dest_radius CHECK (destination_radius_m IS NULL OR destination_radius_m BETWEEN 20 AND 5000);
GO

CREATE INDEX ix_dispatches_gps_open ON dbo.dispatches (status, scheduled_start)
    WHERE status IN ('ASSIGNED','ACCEPTED','IN_PROGRESS');
GO

/* Every existing start / completion was manual (GPS detection did not exist). */
UPDATE dbo.dispatches SET driver_started_at = started_at, start_method = 'MANUAL'
WHERE started_at IS NOT NULL AND driver_started_at IS NULL;
GO
UPDATE dbo.dispatches SET driver_completed_at = completed_at, completion_method = 'MANUAL'
WHERE completed_at IS NOT NULL AND driver_completed_at IS NULL;
GO
UPDATE dbo.dispatches SET gps_status = 'NO_LOCATION' WHERE gps_status IS NULL;
GO

ALTER TABLE dbo.trips ADD dispatch_id bigint NULL;
GO
ALTER TABLE dbo.trips ADD CONSTRAINT fk_trips_dispatch
    FOREIGN KEY (tenant_id, dispatch_id) REFERENCES dbo.dispatches (tenant_id, id);
GO
CREATE INDEX ix_trips_dispatch ON dbo.trips (dispatch_id, start_time) WHERE dispatch_id IS NOT NULL;
GO
