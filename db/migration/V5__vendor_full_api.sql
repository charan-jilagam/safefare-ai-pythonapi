/*
  Storage for the remaining GPSTrackTech endpoints (API_EN.pdf 4.x, 5.2-5.6, 6.x, 7.1, 8.x, 9.x, 10.x).
  Every vendor record has a natural key with a unique constraint, so repeated syncs update rows instead of
  duplicating them. All columns added to existing tables are nullable or defaulted; existing rows are unaffected.
  Secrets (vendor user passwords, the AV SDK temporary token) are never stored.
*/

/* 4.1 recording files on the terminal. Vendor times are compact yyyyMMddHHmmss. */
CREATE TABLE dbo.device_video_files (
    id            bigint IDENTITY(1,1) CONSTRAINT pk_device_video_files PRIMARY KEY,
    tenant_id     bigint NOT NULL,
    device_id     bigint NOT NULL,
    channel       smallint NOT NULL,
    begin_time    datetime2(3) NOT NULL,
    end_time      datetime2(3) NOT NULL,
    data_type     smallint NOT NULL,                  -- 0 audio+video, 1 audio, 2 video
    stream_type   smallint NOT NULL,                  -- 1 main, 2 sub
    file_size_mb  numeric(10,2),
    synced_at     datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
    CONSTRAINT fk_dvf_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id),
    CONSTRAINT uq_dvf_file UNIQUE (device_id, channel, begin_time, end_time, data_type, stream_type)
);
GO

/* 4.4 / 4.5 FTP upload jobs: vendor upload status (0 success, 1 failure, 2 in progress, 3 no record). */
ALTER TABLE dbo.video_export_jobs ADD
    vendor_status  smallint     NULL,
    checked_at     datetime2(3) NULL;
GO

/* 5.2 parking and 5.5 driving periods. */
CREATE TABLE dbo.device_activity_periods (
    id                bigint IDENTITY(1,1) CONSTRAINT pk_device_activity_periods PRIMARY KEY,
    tenant_id         bigint NOT NULL,
    device_id         bigint NOT NULL,
    kind              varchar(10) NOT NULL,
    start_time        datetime2(3) NOT NULL,
    end_time          datetime2(3),
    duration_seconds  integer,
    duration_text     varchar(40),                     -- vendor text, e.g. "1h 2m 3s"
    device_type       varchar(60),
    synced_at         datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
    CONSTRAINT fk_dap_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id),
    CONSTRAINT ck_dap_kind CHECK (kind IN ('PARKING','DRIVING')),
    CONSTRAINT uq_dap_period UNIQUE (device_id, kind, start_time)
);
GO
CREATE INDEX ix_dap_tenant_time ON dbo.device_activity_periods (tenant_id, kind, start_time DESC);
GO

/* 5.6 mileage per requested period (the vendor reports whole days). */
CREATE TABLE dbo.device_mileage_reports (
    id                bigint IDENTITY(1,1) CONSTRAINT pk_device_mileage_reports PRIMARY KEY,
    tenant_id         bigint NOT NULL,
    device_id         bigint NOT NULL,
    period_start      date NOT NULL,
    period_end        date NOT NULL,
    distance_km       numeric(12,3),
    start_mileage_km  numeric(14,3),
    end_mileage_km    numeric(14,3),
    plate_color       varchar(30),
    synced_at         datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
    CONSTRAINT fk_dmr_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id),
    CONSTRAINT uq_dmr_period UNIQUE (device_id, period_start, period_end)
);
GO

/* 5.3 multimedia (photos and videos captured by the terminal). */
CREATE TABLE dbo.device_media (
    id             bigint IDENTITY(1,1) CONSTRAINT pk_device_media PRIMARY KEY,
    tenant_id      bigint NOT NULL,
    device_id      bigint NOT NULL,
    channel        smallint,
    media_type     smallint NOT NULL,                 -- 0 image, 1 video
    trigger_type   smallint,                          -- vendor multiType: 0 platform, 1 timed, 2 robbery, ...
    operator_user  varchar(100),
    captured_at    datetime2(3),                      -- vendor operatorTime
    lat            float,
    lon            float,
    start_time     datetime2(3),
    end_time       datetime2(3),
    file_path      varchar(500) NOT NULL,
    preview_url    varchar(1000),
    synced_at      datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
    CONSTRAINT fk_device_media_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id),
    CONSTRAINT ck_device_media_type CHECK (media_type IN (0, 1)),
    CONSTRAINT uq_device_media_file UNIQUE (device_id, file_path)
);
GO
CREATE INDEX ix_device_media_tenant_time ON dbo.device_media (tenant_id, captured_at DESC);
GO

/* 6.x vendor platform accounts (the key owner and its sub-users). Passwords are never stored. */
CREATE TABLE dbo.vendor_users (
    id                     bigint IDENTITY(1,1) CONSTRAINT pk_vendor_users PRIMARY KEY,
    tenant_id              bigint NOT NULL CONSTRAINT fk_vendor_users_tenant_id REFERENCES dbo.tenants(id),
    vendor_user_id         bigint NOT NULL,
    parent_vendor_user_id  bigint,
    user_name              varchar(100),
    name                   varchar(150),
    email                  nvarchar(320),
    phone                  varchar(30),
    white_ip               varchar(300),
    remark                 varchar(500),
    weight                 integer,
    is_key_owner           bit NOT NULL DEFAULT (0),
    synced_at              datetime2(3),
    created_at             datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
    deleted_at             datetime2(3),
    CONSTRAINT uq_vendor_users_vendor UNIQUE (tenant_id, vendor_user_id)
);
GO

/* 7.1 device authorization (renewal); consumes vendor coins. */
CREATE TABLE dbo.device_renewals (
    id              bigint IDENTITY(1,1) CONSTRAINT pk_device_renewals PRIMARY KEY,
    tenant_id       bigint NOT NULL CONSTRAINT fk_device_renewals_tenant_id REFERENCES dbo.tenants(id),
    requested_by    bigint,
    years           smallint NOT NULL,
    terminal_nos    nvarchar(max) NOT NULL,
    coins_consumed  numeric(12,2),
    success_count   integer,
    created_at      datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
    CONSTRAINT fk_device_renewals_user FOREIGN KEY (tenant_id, requested_by) REFERENCES dbo.users (tenant_id, id),
    CONSTRAINT ck_device_renewals_years CHECK (years BETWEEN 1 AND 10)
);
GO

/* 8.2 / 8.4 command results. */
ALTER TABLE dbo.command_targets ADD
    vendor_cmd_type  integer     NULL,
    vendor_result    varchar(20) NULL;
GO

/* 8.1 terminal attributes (808 protocol), filled from the command result. */
ALTER TABLE dbo.devices ADD
    iccid                  varchar(30)   NULL,
    terminal_model         varchar(60)   NULL,
    hardware_version       varchar(60)   NULL,
    firmware_version       varchar(200)  NULL,
    terminal_properties    nvarchar(max) NULL,
    properties_synced_at   datetime2(3)  NULL;
GO

/* 8.30 data uploaded by the device (pass-through). */
CREATE TABLE dbo.device_passthrough_messages (
    id                 bigint IDENTITY(1,1) CONSTRAINT pk_device_passthrough_messages PRIMARY KEY,
    tenant_id          bigint NOT NULL,
    device_id          bigint NOT NULL,
    vendor_message_id  varchar(40) NOT NULL,
    message_type       integer,
    content            nvarchar(max),
    vendor_created_at  datetime2(3),
    vendor_updated_at  datetime2(3),
    synced_at          datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
    CONSTRAINT fk_dpm_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id),
    CONSTRAINT uq_dpm_vendor UNIQUE (tenant_id, device_id, vendor_message_id)
);
GO

/* 9.x / 10.6 custom voices. */
ALTER TABLE dbo.custom_voices ADD
    vendor_user_id     bigint        NULL,
    import_type        smallint      NULL,
    ftp_base_url       varchar(300)  NULL,
    vendor_created_at  datetime2(3)  NULL,
    synced_at          datetime2(3)  NULL,
    deleted_at         datetime2(3)  NULL;
GO

/* 10.x electronic fences: rule settings exactly as the vendor stores them. */
ALTER TABLE dbo.geofences ADD
    rule_types      varchar(30)    NULL,              -- "1,2", "3,14", ...
    rule_param      smallint       NULL,              -- area detection: 0 no driving out, 1 no driving in
    max_speed       integer        NULL,
    param_text      nvarchar(400)  NULL,              -- JSON {"timeRange":..,"inSpeedLimit":..}
    select_type     smallint       NULL,              -- 0 groups, 1 devices
    select_ids      nvarchar(max)  NULL,              -- vendor ids, comma separated
    threshold       smallint       NULL,
    issued          nvarchar(max)  NULL,              -- JSON broadcast settings
    is_global       bit            NULL,
    vendor_user_id  bigint         NULL,
    synced_at       datetime2(3)   NULL;
GO
