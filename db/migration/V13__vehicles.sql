/*
  dbo.vehicles: the organisation's physical vehicles (registration, make/model, chassis/engine numbers), separate from
  the tracking devices installed in them. dbo.devices.vehicle_id links a device to the vehicle it is fitted in; a
  vehicle has at most one active (not deleted) device.

  APIs: POST /api/v1/vehicles, GET /api/v1/vehicles, GET /api/v1/vehicles/available, GET /api/v1/vehicles/{id}.

  Guarded so it can run where the table was already created by hand.
*/

IF OBJECT_ID(N'dbo.vehicles', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.vehicles
    (
        id                  BIGINT IDENTITY(1,1) NOT NULL,
        tenant_id           BIGINT        NOT NULL,
        vehicle_number      VARCHAR(20)   NOT NULL,
        vehicle_type        VARCHAR(50)   NULL,
        make                VARCHAR(100)  NULL,
        model               VARCHAR(100)  NULL,
        year_of_manufacture SMALLINT      NULL,
        chassis_number      VARCHAR(60)   NULL,
        engine_number       VARCHAR(60)   NULL,
        color               VARCHAR(30)   NULL,
        status              VARCHAR(20)   NOT NULL CONSTRAINT df_vehicles_status DEFAULT ('ACTIVE'),
        remarks             VARCHAR(500)  NULL,
        created_at          DATETIME2(3)  NOT NULL CONSTRAINT df_vehicles_created DEFAULT (SYSUTCDATETIME()),
        updated_at          DATETIME2(3)  NOT NULL CONSTRAINT df_vehicles_updated DEFAULT (SYSUTCDATETIME()),
        deleted_at          DATETIME2(3)  NULL,
        CONSTRAINT pk_vehicles PRIMARY KEY (id),
        CONSTRAINT uq_vehicles_tenant_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_vehicles_tenant_number UNIQUE (tenant_id, vehicle_number),
        CONSTRAINT fk_vehicles_tenant FOREIGN KEY (tenant_id) REFERENCES dbo.tenants (id)
    );
END
GO

IF COL_LENGTH(N'dbo.devices', N'vehicle_id') IS NULL
    ALTER TABLE dbo.devices ADD vehicle_id BIGINT NULL;
GO

IF OBJECT_ID(N'dbo.fk_devices_vehicle', N'F') IS NULL
    ALTER TABLE dbo.devices ADD CONSTRAINT fk_devices_vehicle
        FOREIGN KEY (tenant_id, vehicle_id) REFERENCES dbo.vehicles (tenant_id, id);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'dbo.devices') AND name = N'uq_devices_active_vehicle')
    CREATE UNIQUE INDEX uq_devices_active_vehicle ON dbo.devices (tenant_id, vehicle_id)
        WHERE vehicle_id IS NOT NULL AND deleted_at IS NULL;
GO

-- Permissions: vehicle.read follows device.read, vehicle.create follows device.create (ADMIN gets every TENANT code).
INSERT INTO dbo.permissions (code, description, scope)
SELECT v.code, v.description, 'TENANT'
FROM (VALUES ('vehicle.read',   'View vehicles'),
             ('vehicle.create', 'Register vehicles')) AS v (code, description)
WHERE NOT EXISTS (SELECT 1 FROM dbo.permissions p WHERE p.code = v.code);
GO

INSERT INTO dbo.role_permissions (tenant_id, role_id, permission_code)
SELECT rp.tenant_id, rp.role_id, m.new_code
FROM dbo.role_permissions rp
JOIN (VALUES ('device.read', 'vehicle.read'), ('device.create', 'vehicle.create')) AS m (old_code, new_code)
  ON m.old_code = rp.permission_code
WHERE NOT EXISTS (SELECT 1 FROM dbo.role_permissions x
                  WHERE x.tenant_id = rp.tenant_id AND x.role_id = rp.role_id AND x.permission_code = m.new_code);
GO
