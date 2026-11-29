/*
  dbo.BMS: actual passenger counts per stop visit (boarded, alighted, on board after the stop), used to check the
  sensor counts (GET /api/v1/devices/{id}/stops/comparison).

  The table was first created by hand on the Safe-Fare database (2026-11-02); this migration creates it with the same
  definition where it does not exist yet, so other environments get it too. Guarded: on Safe-Fare it only adds the
  stop_id index that the comparison query uses.
*/

IF OBJECT_ID(N'dbo.BMS', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.BMS (
        bms_id              BIGINT IDENTITY(1,1) NOT NULL,
        tenant_id           BIGINT        NOT NULL,
        device_id           BIGINT        NOT NULL,
        stop_id             BIGINT        NOT NULL,
        stop_sequence       INT           NOT NULL,
        stop_name           VARCHAR(200)  NOT NULL,
        lat                 DECIMAL(9,6)  NOT NULL,
        lon                 DECIMAL(9,6)  NOT NULL,
        stop_visit_time     DATETIME2(3)  NOT NULL,
        passengers_boarded  INT           NOT NULL,
        passengers_alighted INT           NOT NULL,
        passenger_count     INT           NOT NULL,   -- actual passengers on board after this stop
        CONSTRAINT pk_bms PRIMARY KEY CLUSTERED (bms_id),
        CONSTRAINT uq_bms_device_time UNIQUE (device_id, stop_visit_time),
        CONSTRAINT fk_bms_device FOREIGN KEY (device_id) REFERENCES dbo.devices (id),
        CONSTRAINT fk_bms_tenant FOREIGN KEY (tenant_id) REFERENCES dbo.tenants (id),
        CONSTRAINT fk_bms_stop   FOREIGN KEY (stop_id)   REFERENCES dbo.stops (stop_id),
        CONSTRAINT ck_bms_counts CHECK (passengers_boarded >= 0 AND passengers_alighted >= 0 AND passenger_count >= 0)
    );
END
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbo.BMS') AND name = N'ix_bms_stop')
    CREATE INDEX ix_bms_stop ON dbo.BMS (stop_id, device_id) INCLUDE (tenant_id, stop_visit_time);
GO
