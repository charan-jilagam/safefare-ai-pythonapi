/*
  Bus capacity monitoring and passenger-count alerts.

  - dbo.vehicles.passenger_capacity: capacity of the vehicle a tracking device is fitted in (devices.vehicle_id).
    NULL = use fleet.passenger-count.default-bus-capacity (44). Capacity is monitored only: counts above it are kept
    unchanged and flagged, readings are never rejected because of it.

  - dbo.passenger_alerts: history of flagged stop visits, one row per (stop visit, alert type):
      ACTUAL_OVER_CAPACITY  BMS actual count above capacity
      SENSOR_OVER_CAPACITY  IR sensor count above capacity
      SENSOR_MISMATCH       a new sensor-vs-BMS discrepancy appeared at this stop
    The counts at the time of flagging are recorded. Rows are never updated or deleted by the application, so
    over-capacity history is kept even if source data changes later. Passenger counts themselves are not stored:
    they are derived from dbo.stops, dbo.BMS and dbo.sensor, which are never modified by the calculation.

  Guarded, safe to re-run.
*/

IF COL_LENGTH(N'dbo.vehicles', N'passenger_capacity') IS NULL
    ALTER TABLE dbo.vehicles ADD passenger_capacity SMALLINT NULL;
GO

IF OBJECT_ID(N'dbo.ck_vehicles_passenger_capacity', N'C') IS NULL
    ALTER TABLE dbo.vehicles ADD CONSTRAINT ck_vehicles_passenger_capacity
        CHECK (passenger_capacity IS NULL OR passenger_capacity BETWEEN 1 AND 1000);
GO

IF OBJECT_ID(N'dbo.passenger_alerts', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.passenger_alerts (
        id               BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT pk_passenger_alerts PRIMARY KEY,
        tenant_id        BIGINT        NOT NULL CONSTRAINT fk_passenger_alerts_tenant REFERENCES dbo.tenants (id),
        device_id        BIGINT        NOT NULL CONSTRAINT fk_passenger_alerts_device REFERENCES dbo.devices (id),
        stop_id          BIGINT        NOT NULL CONSTRAINT fk_passenger_alerts_stop REFERENCES dbo.stops (stop_id),
        alert_type       VARCHAR(30)   NOT NULL,
        stop_name        VARCHAR(200)  NOT NULL,
        stop_visit_time  DATETIME2(3)  NOT NULL,
        bus_capacity     INT           NOT NULL,
        actual_count     INT           NULL,
        sensor_count     INT           NULL,
        difference       INT           NULL,
        over_capacity_by INT           NULL,
        notified         BIT           NOT NULL CONSTRAINT df_passenger_alerts_notified DEFAULT (0),
        created_at       DATETIME2(3)  NOT NULL CONSTRAINT df_passenger_alerts_created DEFAULT (SYSUTCDATETIME()),
        CONSTRAINT uq_passenger_alerts_stop_type UNIQUE (stop_id, alert_type),
        CONSTRAINT ck_passenger_alerts_type
            CHECK (alert_type IN ('ACTUAL_OVER_CAPACITY', 'SENSOR_OVER_CAPACITY', 'SENSOR_MISMATCH'))
    );
END
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbo.passenger_alerts') AND name = N'ix_passenger_alerts_device_time')
    CREATE INDEX ix_passenger_alerts_device_time
        ON dbo.passenger_alerts (tenant_id, device_id, stop_visit_time) INCLUDE (alert_type);
GO
