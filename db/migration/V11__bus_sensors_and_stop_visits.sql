/*
  Bus IoT sensor readings and stop-wise passenger counts.

  Adds exactly three application tables and reuses dbo.tenants / dbo.devices (both keyed by bigint "id"):
    dbo.sensor_types  sensor catalog (seeded: 1 smoke, 2 ultrasonic, 3 IR passenger count, 4 seat pressure)
    dbo.sensor        raw readings, one row per (device, sensor, timestamp); sensor_data is text (never assumed numeric)
    dbo.stops         stop-visit history: one row per bus visit to a stop, with the onboard count at that visit

  Stop locations are NOT stored here: they are the existing geofences (POINT / AREA) bound to the bus or its group
  (dbo.geofences, dbo.geofence_points, dbo.geofence_bindings). GPS comes from the existing dbo.device_positions.

  Every statement is guarded, so the script is safe on a database where some of these objects already exist.
  Also adds two TENANT permissions: sensor.ingest (send readings, recalculate visits) and sensor.read (read readings
  and stop visits). ADMIN has every TENANT permission by policy; sensor.read is granted wherever track.read is.
*/

IF OBJECT_ID(N'dbo.sensor_types', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.sensor_types (
        sensor_sub_id  int          NOT NULL CONSTRAINT pk_sensor_types PRIMARY KEY,
        sensor_name    varchar(100) NOT NULL CONSTRAINT uq_sensor_types_name UNIQUE,
        description    varchar(500) NULL
    );
END
GO

MERGE dbo.sensor_types AS t
USING (VALUES
    (1, 'Smoke Sensor',      'Detects smoke or potential fire inside the bus'),
    (2, 'Ultrasonic Sensor', 'Detects nearby objects using ultrasonic measurements'),
    (3, 'IR Sensor',         'Detects passengers and supplies passenger-count readings'),
    (4, 'Pressure Sensor',   'Detects seat occupancy')
) AS s (sensor_sub_id, sensor_name, description)
ON t.sensor_sub_id = s.sensor_sub_id
WHEN NOT MATCHED BY TARGET THEN
    INSERT (sensor_sub_id, sensor_name, description) VALUES (s.sensor_sub_id, s.sensor_name, s.description);
GO

/*
  Primary key (device_id, sensor_id, timestamp) instead of (sensor_id, timestamp): sensor_id is supplied by the bus
  and is not guaranteed to be unique across buses or tenants (two buses can both report "IR-1"). Scoping it by the
  device makes a retried message hit the same key (idempotent) without one bus ever blocking another.
*/
IF OBJECT_ID(N'dbo.sensor', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.sensor (
        sensor_id      varchar(100) NOT NULL,
        sensor_sub_id  int          NOT NULL
            CONSTRAINT fk_sensor_sensor_type REFERENCES dbo.sensor_types (sensor_sub_id),
        tenant_id      bigint       NOT NULL
            CONSTRAINT fk_sensor_tenant REFERENCES dbo.tenants (id),
        tenant_name    varchar(200) NOT NULL,
        device_id      bigint       NOT NULL
            CONSTRAINT fk_sensor_device REFERENCES dbo.devices (id),
        [timestamp]    datetime2(3) NOT NULL,
        sensor_data    varchar(500) NOT NULL,
        active_status  bit          NOT NULL CONSTRAINT df_sensor_active_status DEFAULT (1),
        CONSTRAINT pk_sensor PRIMARY KEY CLUSTERED (device_id, sensor_id, [timestamp])
    );
END
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbo.sensor') AND name = N'ix_sensor_device_type_time')
    CREATE INDEX ix_sensor_device_type_time
        ON dbo.sensor (device_id, sensor_sub_id, [timestamp] DESC)
        INCLUDE (sensor_data, active_status);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbo.sensor') AND name = N'ix_sensor_tenant_time')
    CREATE INDEX ix_sensor_tenant_time ON dbo.sensor (tenant_id, [timestamp] DESC);
GO

IF OBJECT_ID(N'dbo.stops', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.stops (
        stop_id          bigint IDENTITY(1,1) NOT NULL CONSTRAINT pk_stops PRIMARY KEY,
        device_id        bigint        NOT NULL
            CONSTRAINT fk_stops_device REFERENCES dbo.devices (id),
        stop_name        varchar(200)  NOT NULL,
        lat              decimal(9,6)  NOT NULL,
        lon              decimal(9,6)  NOT NULL,
        -- NULL = no valid IR reading during the visit (never a guessed value). Onboard snapshot, not boardings.
        count_of_people  int           NULL,
        stop_visit_time  datetime2(3)  NOT NULL,
        CONSTRAINT ck_stops_lat   CHECK (lat BETWEEN -90 AND 90),
        CONSTRAINT ck_stops_lon   CHECK (lon BETWEEN -180 AND 180),
        CONSTRAINT ck_stops_count CHECK (count_of_people IS NULL OR count_of_people >= 0)
    );
END
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbo.stops') AND name = N'ix_stops_device_time')
    CREATE INDEX ix_stops_device_time
        ON dbo.stops (device_id, stop_visit_time)
        INCLUDE (stop_name, lat, lon, count_of_people);
GO

INSERT INTO dbo.permissions (code, description, scope)
SELECT v.code, v.description, 'TENANT'
FROM (VALUES ('sensor.ingest', 'Send bus sensor readings and recalculate stop visits'),
             ('sensor.read',   'View bus sensor readings and stop-wise passenger counts')) AS v (code, description)
WHERE NOT EXISTS (SELECT 1 FROM dbo.permissions p WHERE p.code = v.code);
GO

INSERT INTO dbo.role_permissions (tenant_id, role_id, permission_code)
SELECT rp.tenant_id, rp.role_id, 'sensor.read'
FROM dbo.role_permissions rp
WHERE rp.permission_code = 'track.read'
  AND NOT EXISTS (SELECT 1 FROM dbo.role_permissions x
                  WHERE x.tenant_id = rp.tenant_id AND x.role_id = rp.role_id AND x.permission_code = 'sensor.read');
GO
