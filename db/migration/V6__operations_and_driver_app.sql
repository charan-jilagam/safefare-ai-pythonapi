/*
  Storage for the Web-app-Feautures.xlsx operations features: driver profile and licence details,
  dispatches (trip assignments to a driver and vehicle), driver swap requests, leave requests, shifts and
  shift readiness checklists. Additive only: new tables, and nullable columns on dbo.drivers, so existing
  rows are unaffected.
*/

/* Driver Management, Licence and Expiry Details, Driver Personal Information. */
ALTER TABLE dbo.drivers ADD
    email                    nvarchar(320) NULL,
    address                  nvarchar(500) NULL,
    date_of_birth            date          NULL,
    emergency_contact_name   varchar(150)  NULL,
    emergency_contact_phone  varchar(30)   NULL,
    licence_class            varchar(30)   NULL,
    licence_issued_on        date          NULL,
    licence_expires_on       date          NULL,
    hired_on                 date          NULL;
GO
CREATE INDEX ix_drivers_licence_expiry ON dbo.drivers (tenant_id, licence_expires_on)
    WHERE deleted_at IS NULL AND licence_expires_on IS NOT NULL;
GO
/* A sign-in user is linked to at most one driver profile (driver mobile app). */
CREATE UNIQUE INDEX uq_drivers_user ON dbo.drivers (tenant_id, user_id) WHERE user_id IS NOT NULL AND deleted_at IS NULL;
GO

/* Planned trips assigned to a driver and a vehicle (Mobile Driver Assignment, Trip Worksheet, Trip Acceptance). */
CREATE TABLE dbo.dispatches (
    id               bigint IDENTITY(1,1) CONSTRAINT pk_dispatches PRIMARY KEY,
    tenant_id        bigint NOT NULL CONSTRAINT fk_dispatches_tenant_id REFERENCES dbo.tenants(id),
    device_id        bigint NOT NULL,
    driver_id        bigint NOT NULL,
    title            nvarchar(150) NOT NULL,
    origin           nvarchar(300),
    destination      nvarchar(300),
    route_notes      nvarchar(1000),
    instructions     nvarchar(1000),
    reporting_time   datetime2(3),
    scheduled_start  datetime2(3) NOT NULL,
    scheduled_end    datetime2(3) NOT NULL,
    status           varchar(15) NOT NULL DEFAULT 'ASSIGNED',
    decline_reason   nvarchar(500),
    cancel_reason    nvarchar(500),
    responded_at     datetime2(3),
    started_at       datetime2(3),
    completed_at     datetime2(3),
    created_by       bigint,
    created_at       datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
    updated_at       datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
    CONSTRAINT uq_dispatches_tenant_id UNIQUE (tenant_id, id),
    CONSTRAINT fk_dispatches_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id),
    CONSTRAINT fk_dispatches_driver FOREIGN KEY (tenant_id, driver_id) REFERENCES dbo.drivers (tenant_id, id),
    CONSTRAINT fk_dispatches_creator FOREIGN KEY (tenant_id, created_by) REFERENCES dbo.users (tenant_id, id),
    CONSTRAINT ck_dispatches_status CHECK (status IN ('ASSIGNED','ACCEPTED','DECLINED','IN_PROGRESS','COMPLETED','CANCELLED')),
    CONSTRAINT ck_dispatches_range CHECK (scheduled_end > scheduled_start),
    CONSTRAINT ck_dispatches_reporting CHECK (reporting_time IS NULL OR reporting_time <= scheduled_start)
);
GO
CREATE INDEX ix_dispatches_tenant_start ON dbo.dispatches (tenant_id, scheduled_start);
GO
CREATE INDEX ix_dispatches_driver_start ON dbo.dispatches (driver_id, scheduled_start);
GO
CREATE INDEX ix_dispatches_device_start ON dbo.dispatches (device_id, scheduled_start);
GO

/* Driver Swap and Reassignment Approval. to_driver_id is null when a driver asks to be replaced by anyone. */
CREATE TABLE dbo.dispatch_swap_requests (
    id              bigint IDENTITY(1,1) CONSTRAINT pk_dispatch_swap_requests PRIMARY KEY,
    tenant_id       bigint NOT NULL,
    dispatch_id     bigint NOT NULL,
    from_driver_id  bigint NOT NULL,
    to_driver_id    bigint,
    reason          nvarchar(500),
    status          varchar(10) NOT NULL DEFAULT 'PENDING',
    requested_by    bigint,
    decided_by      bigint,
    decided_at      datetime2(3),
    decision_note   nvarchar(500),
    created_at      datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
    CONSTRAINT fk_dsr_dispatch FOREIGN KEY (tenant_id, dispatch_id) REFERENCES dbo.dispatches (tenant_id, id),
    CONSTRAINT fk_dsr_from_driver FOREIGN KEY (tenant_id, from_driver_id) REFERENCES dbo.drivers (tenant_id, id),
    CONSTRAINT fk_dsr_to_driver FOREIGN KEY (tenant_id, to_driver_id) REFERENCES dbo.drivers (tenant_id, id),
    CONSTRAINT fk_dsr_requested_by FOREIGN KEY (tenant_id, requested_by) REFERENCES dbo.users (tenant_id, id),
    CONSTRAINT fk_dsr_decided_by FOREIGN KEY (tenant_id, decided_by) REFERENCES dbo.users (tenant_id, id),
    CONSTRAINT ck_dsr_status CHECK (status IN ('PENDING','APPROVED','REJECTED','CANCELLED')),
    CONSTRAINT ck_dsr_drivers CHECK (to_driver_id IS NULL OR to_driver_id <> from_driver_id)
);
GO
CREATE UNIQUE INDEX uq_dsr_pending ON dbo.dispatch_swap_requests (dispatch_id) WHERE status = 'PENDING';
GO
CREATE INDEX ix_dsr_tenant_status ON dbo.dispatch_swap_requests (tenant_id, status, created_at DESC);
GO

/* Driver Leave Request / Driver Leave Approval. Dates are inclusive calendar days. */
CREATE TABLE dbo.driver_leave_requests (
    id             bigint IDENTITY(1,1) CONSTRAINT pk_driver_leave_requests PRIMARY KEY,
    tenant_id      bigint NOT NULL,
    driver_id      bigint NOT NULL,
    leave_type     varchar(10) NOT NULL,
    start_date     date NOT NULL,
    end_date       date NOT NULL,
    reason         nvarchar(500),
    status         varchar(10) NOT NULL DEFAULT 'PENDING',
    requested_by   bigint,
    decided_by     bigint,
    decided_at     datetime2(3),
    decision_note  nvarchar(500),
    created_at     datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
    updated_at     datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
    CONSTRAINT fk_dlr_driver FOREIGN KEY (tenant_id, driver_id) REFERENCES dbo.drivers (tenant_id, id),
    CONSTRAINT fk_dlr_requested_by FOREIGN KEY (tenant_id, requested_by) REFERENCES dbo.users (tenant_id, id),
    CONSTRAINT fk_dlr_decided_by FOREIGN KEY (tenant_id, decided_by) REFERENCES dbo.users (tenant_id, id),
    CONSTRAINT ck_dlr_type CHECK (leave_type IN ('CASUAL','SICK','ANNUAL','UNPAID','OTHER')),
    CONSTRAINT ck_dlr_status CHECK (status IN ('PENDING','APPROVED','REJECTED','CANCELLED')),
    CONSTRAINT ck_dlr_range CHECK (end_date >= start_date)
);
GO
CREATE INDEX ix_dlr_tenant_dates ON dbo.driver_leave_requests (tenant_id, start_date, end_date);
GO
CREATE INDEX ix_dlr_driver ON dbo.driver_leave_requests (driver_id, start_date DESC);
GO

/* Driver Shift Start and End, Current Shift and Working Hours. At most one open shift per driver. */
CREATE TABLE dbo.driver_shifts (
    id                 bigint IDENTITY(1,1) CONSTRAINT pk_driver_shifts PRIMARY KEY,
    tenant_id          bigint NOT NULL,
    driver_id          bigint NOT NULL,
    device_id          bigint,
    started_at         datetime2(3) NOT NULL,
    ended_at           datetime2(3),
    start_lat          float,
    start_lon          float,
    end_lat            float,
    end_lon            float,
    start_odometer_km  numeric(12,1),
    end_odometer_km    numeric(12,1),
    note               nvarchar(500),
    created_at         datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
    CONSTRAINT fk_shifts_driver FOREIGN KEY (tenant_id, driver_id) REFERENCES dbo.drivers (tenant_id, id),
    CONSTRAINT fk_shifts_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id),
    CONSTRAINT ck_shifts_range CHECK (ended_at IS NULL OR ended_at >= started_at),
    CONSTRAINT ck_shifts_odometer CHECK (end_odometer_km IS NULL OR start_odometer_km IS NULL OR end_odometer_km >= start_odometer_km)
);
GO
CREATE UNIQUE INDEX uq_driver_shifts_open ON dbo.driver_shifts (driver_id) WHERE ended_at IS NULL;
GO
CREATE INDEX ix_driver_shifts_tenant_time ON dbo.driver_shifts (tenant_id, driver_id, started_at DESC);
GO

/* Driver Shift Readiness Checklist. items is a JSON array of {key, label, passed, note}. */
CREATE TABLE dbo.driver_checklists (
    id            bigint IDENTITY(1,1) CONSTRAINT pk_driver_checklists PRIMARY KEY,
    tenant_id     bigint NOT NULL,
    driver_id     bigint NOT NULL,
    device_id     bigint,
    dispatch_id   bigint,
    shift_id      bigint CONSTRAINT fk_checklists_shift_id REFERENCES dbo.driver_shifts(id),
    items         nvarchar(max) NOT NULL,
    all_passed    bit NOT NULL,
    failed_count  smallint NOT NULL DEFAULT 0,
    note          nvarchar(500),
    submitted_at  datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
    CONSTRAINT fk_checklists_driver FOREIGN KEY (tenant_id, driver_id) REFERENCES dbo.drivers (tenant_id, id),
    CONSTRAINT fk_checklists_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id),
    CONSTRAINT fk_checklists_dispatch FOREIGN KEY (tenant_id, dispatch_id) REFERENCES dbo.dispatches (tenant_id, id)
);
GO
CREATE INDEX ix_checklists_tenant_time ON dbo.driver_checklists (tenant_id, driver_id, submitted_at DESC);
GO
