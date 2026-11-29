/*
SafeFare fleet BFF schema for Microsoft SQL Server.
Applied by Flyway to the [Safe-Fare] database. Every object is schema-qualified (dbo) because
the migration login's default schema is not dbo. All constraints are explicitly named.
PostgreSQL-only partitioning, exclusion constraints, extensions and GIN/GiST/BRIN indexes
are omitted; high-volume tables are ordinary SQL Server tables. All time fields use datetime2(3)
and UTC defaults use SYSUTCDATETIME(). JSON payloads are stored as nvarchar(max).
*/

CREATE TABLE dbo.tenants (
  id          bigint IDENTITY(1,1) CONSTRAINT pk_tenants PRIMARY KEY,
  code        varchar(50)  NOT NULL,
  name        varchar(200) NOT NULL,
  status      varchar(20)  NOT NULL DEFAULT 'ACTIVE',
  s3_prefix   varchar(100) NOT NULL,
  timezone    varchar(50)  NOT NULL DEFAULT 'UTC',
  created_at  datetime2(3)  NOT NULL DEFAULT SYSUTCDATETIME(),
  updated_at  datetime2(3)  NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT uq_tenants_code UNIQUE (code),
  CONSTRAINT uq_tenants_s3_prefix UNIQUE (s3_prefix),
  CONSTRAINT ck_tenants_status CHECK (status IN ('ACTIVE','SUSPENDED','CLOSED'))
);

GO
-- One row per vendor account (vendor "secret key" is kept in a secrets manager).
CREATE TABLE dbo.vendor_accounts (
  id                      bigint IDENTITY(1,1) CONSTRAINT pk_vendor_accounts PRIMARY KEY,
  tenant_id               bigint NOT NULL CONSTRAINT fk_vendor_accounts_tenant_id REFERENCES dbo.tenants(id),
  name                    varchar(100) NOT NULL,
  base_url                varchar(300) NOT NULL DEFAULT 'https://y.gpstracktech.com/api',
  api_version             varchar(10)  NOT NULL DEFAULT '1.0',
  secret_ref              varchar(300) NOT NULL,         -- e.g. AWS Secrets Manager ARN
  vendor_user_id          bigint,                        -- root user id on vendor side
  status                  varchar(20)  NOT NULL DEFAULT 'ACTIVE',
  positions_interval_sec  smallint     NOT NULL DEFAULT 30,
  alarms_interval_sec     smallint     NOT NULL DEFAULT 60,
  max_requests_per_min    smallint     NOT NULL DEFAULT 60,
  last_ok_at              datetime2(3),
  created_at              datetime2(3)  NOT NULL DEFAULT SYSUTCDATETIME(),
  updated_at              datetime2(3)  NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT uq_vendor_accounts_tenant_name UNIQUE (tenant_id, name),
  CONSTRAINT uq_vendor_accounts_tenant_id UNIQUE (tenant_id, id),
  CONSTRAINT ck_vendor_accounts_status CHECK (status IN ('ACTIVE','PAUSED','DISABLED')),
  CONSTRAINT ck_vendor_accounts_intervals CHECK (positions_interval_sec >= 5 AND alarms_interval_sec >= 5)
);


GO
-- ---------------------------------------------------------------------
-- 2. Identity, roles, permissions, preferences
-- ---------------------------------------------------------------------

CREATE TABLE dbo.roles (
    role_id      BIGINT IDENTITY(1,1) CONSTRAINT pk_roles PRIMARY KEY,
    code         VARCHAR(30) NOT NULL CONSTRAINT uq_roles_code UNIQUE,
    description  VARCHAR(200) NOT NULL
);

GO
CREATE TABLE dbo.permissions (
    code         VARCHAR(60) CONSTRAINT pk_permissions PRIMARY KEY,
    description  VARCHAR(200) NOT NULL
);

GO
CREATE TABLE dbo.role_permissions (
    role_id        BIGINT NOT NULL
                   CONSTRAINT fk_role_permissions_role_id REFERENCES dbo.roles(role_id) ON DELETE CASCADE,
    permission_code VARCHAR(60) NOT NULL
                   CONSTRAINT fk_role_permissions_permission_code REFERENCES dbo.permissions(code) ON DELETE CASCADE,
    CONSTRAINT pk_role_permissions PRIMARY KEY (role_id, permission_code)
);

GO
CREATE TABLE dbo.users (
    id                  BIGINT IDENTITY(1,1) CONSTRAINT pk_users PRIMARY KEY,
    tenant_id           BIGINT NOT NULL CONSTRAINT fk_users_tenant_id REFERENCES dbo.tenants(id),
    parent_user_id      BIGINT,
    email               nvarchar(320),
    phone               VARCHAR(30),
    display_name        VARCHAR(150) NOT NULL,
    password_hash       VARCHAR(255),
    role_id             BIGINT NOT NULL CONSTRAINT fk_users_role_id REFERENCES dbo.roles(role_id),
    vendor_user_id      BIGINT,
    status              VARCHAR(20) NOT NULL DEFAULT 'ACTIVE',
    locale              VARCHAR(10) NOT NULL DEFAULT 'en',
    timezone            VARCHAR(50),
    mfa_enabled         bit NOT NULL DEFAULT (0),
    failed_login_count  SMALLINT NOT NULL DEFAULT 0,
    locked_until        datetime2(3),
    last_login_at       datetime2(3),
    created_at          datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
    updated_at          datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
    deleted_at          datetime2(3),

    CONSTRAINT uq_users_tenant_id
        UNIQUE (tenant_id, id),

    CONSTRAINT fk_users_parent
        FOREIGN KEY (tenant_id, parent_user_id)
        REFERENCES dbo.users (tenant_id, id),

    CONSTRAINT ck_users_status
        CHECK (status IN ('ACTIVE', 'INVITED', 'DISABLED')),

    CONSTRAINT ck_users_contact
        CHECK (email IS NOT NULL OR phone IS NOT NULL)
);

GO
CREATE UNIQUE INDEX uq_users_tenant_email ON dbo.users (tenant_id, email)
    WHERE deleted_at IS NULL AND email IS NOT NULL;

CREATE UNIQUE INDEX uq_users_tenant_phone ON dbo.users (tenant_id, phone)
    WHERE deleted_at IS NULL AND phone IS NOT NULL;

CREATE UNIQUE INDEX uq_users_tenant_vendor_user ON dbo.users (tenant_id, vendor_user_id)
    WHERE vendor_user_id IS NOT NULL;

CREATE INDEX ix_users_parent ON dbo.users (tenant_id, parent_user_id);
GO
CREATE INDEX ix_users_role ON dbo.users (role_id);
GO
-- ---------------------------------------------------------------------
-- 2A. Backend-managed menus and submenus
-- ---------------------------------------------------------------------

CREATE TABLE dbo.menu_items (
    id                       BIGINT IDENTITY(1,1) CONSTRAINT pk_menu_items PRIMARY KEY,
    parent_id                BIGINT
                             CONSTRAINT fk_menu_items_parent_id REFERENCES dbo.menu_items(id)
                             ON DELETE NO ACTION,

    menu_key                 VARCHAR(100) NOT NULL CONSTRAINT uq_menu_items_menu_key UNIQUE,
    title                    VARCHAR(120) NOT NULL,
    route_key                VARCHAR(100),
    route_path               VARCHAR(255),
    icon                     VARCHAR(100),

    required_permission_code VARCHAR(60)
                             CONSTRAINT fk_menu_items_required_permission_code REFERENCES dbo.permissions(code)
                             ON DELETE NO ACTION,

    sort_order               INTEGER NOT NULL DEFAULT 0,
    is_visible               bit NOT NULL DEFAULT (1),
    is_active                bit NOT NULL DEFAULT (1),

    created_at               datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
    updated_at               datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),

    CONSTRAINT ck_menu_not_own_parent
        CHECK (parent_id IS NULL OR parent_id <> id)
);

GO
CREATE INDEX ix_menu_items_parent_order ON dbo.menu_items (parent_id, sort_order);
GO
CREATE INDEX ix_menu_items_permission ON dbo.menu_items (required_permission_code);
GO
-- route_path should map to an actual, registered frontend screen.
-- The database does not create frontend components automatically.


CREATE TABLE dbo.user_refresh_tokens (
  id           uniqueidentifier CONSTRAINT pk_user_refresh_tokens PRIMARY KEY DEFAULT NEWID(),
  tenant_id    bigint NOT NULL,
  user_id      bigint NOT NULL,
  token_hash   char(64) NOT NULL,                         -- SHA-256 of the token
  issued_at    datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  expires_at   datetime2(3) NOT NULL,
  revoked_at   datetime2(3),
  user_agent   varchar(300),
  ip_address   varchar(45),
  CONSTRAINT fk_refresh_user FOREIGN KEY (tenant_id, user_id) REFERENCES dbo.users (tenant_id, id) ON DELETE CASCADE,
  CONSTRAINT uq_refresh_token_hash UNIQUE (token_hash),
  CONSTRAINT ck_refresh_expiry CHECK (expires_at > issued_at)
);
GO
CREATE INDEX ix_refresh_user ON dbo.user_refresh_tokens (user_id, expires_at DESC);
GO
CREATE TABLE dbo.user_preferences (
  tenant_id               bigint NOT NULL,
  user_id                 bigint NOT NULL,
  theme                   varchar(30)  NOT NULL DEFAULT 'sky_blue',
  night_mode_enabled      bit      NOT NULL DEFAULT (0),
  night_mode_from         time,
  night_mode_to           time,
  map_cluster_enabled     bit      NOT NULL DEFAULT (1),
  home_modules            nvarchar(max)        NOT NULL DEFAULT N'[]',
  device_info_fields      nvarchar(max)        NOT NULL DEFAULT N'[]',
  video_layout            varchar(20)  NOT NULL DEFAULT 'GRID_4',
  video_auto_stop_min     smallint,
  track_alarm_type_ids    nvarchar(max)    NOT NULL DEFAULT N'[]',
  alarm_popup_close_sec   smallint     NOT NULL DEFAULT 30,
  alarm_popup_max         smallint     NOT NULL DEFAULT 10,
  expiry_reminder_days    smallint     NOT NULL DEFAULT 7,
  expiry_reminder_mode    varchar(20)  NOT NULL DEFAULT 'POPUP_AND_BADGE',
  updated_at              datetime2(3)  NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT pk_user_preferences PRIMARY KEY (tenant_id, user_id),
  CONSTRAINT fk_prefs_user FOREIGN KEY (tenant_id, user_id) REFERENCES dbo.users (tenant_id, id) ON DELETE CASCADE,
  CONSTRAINT ck_prefs_expiry_days CHECK (expiry_reminder_days IN (0, 3, 7, 30)),
  CONSTRAINT ck_prefs_expiry_mode CHECK (expiry_reminder_mode IN ('NONE','BADGE','POPUP_AND_BADGE'))
);

GO
-- ---------------------------------------------------------------------
-- 3. Reference data (synced from vendor 1.6, 1.7, 5.7)
-- ---------------------------------------------------------------------
CREATE TABLE dbo.protocols (
  code   smallint CONSTRAINT pk_protocols PRIMARY KEY,            -- vendor: 1=808, 2=GT06, 3=V3
  name   varchar(20) NOT NULL CONSTRAINT uq_protocols_name UNIQUE
);

GO
CREATE TABLE dbo.device_models (
  id     integer IDENTITY(1,1) CONSTRAINT pk_device_models PRIMARY KEY,
  name   varchar(60) NOT NULL CONSTRAINT uq_device_models_name UNIQUE
);

GO
CREATE TABLE dbo.device_model_protocols (
  model_id       integer  NOT NULL CONSTRAINT fk_device_model_protocols_model_id REFERENCES dbo.device_models(id) ON DELETE CASCADE,
  protocol_code  smallint NOT NULL CONSTRAINT fk_device_model_protocols_protocol_code REFERENCES dbo.protocols(code),
  CONSTRAINT pk_device_model_protocols PRIMARY KEY (model_id, protocol_code)
);

GO
CREATE TABLE dbo.object_types (
  id        integer CONSTRAINT pk_object_types PRIMARY KEY,           -- vendor id from /vehicle/getDeviceType
  name      varchar(60) NOT NULL,
  category  smallint    NOT NULL,          -- 1 car, 2 people, 3 pets, 4 others
  CONSTRAINT ck_object_types_category CHECK (category BETWEEN 1 AND 4)
);

GO
CREATE TABLE dbo.alarm_types (
  id                 integer CONSTRAINT pk_alarm_types PRIMARY KEY,  -- vendor alarm id
  code               varchar(40)  NOT NULL,
  label              varchar(120) NOT NULL,
  category           smallint     NOT NULL, -- 1 video, 2 ADAS, 3 general, 4 DSM, 5 BSD
  default_severity   smallint     NOT NULL DEFAULT 3,
  is_active          bit      NOT NULL DEFAULT (1),
  updated_at         datetime2(3)  NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT ck_alarm_types_category CHECK (category BETWEEN 1 AND 5),
  CONSTRAINT ck_alarm_types_severity CHECK (default_severity BETWEEN 1 AND 4)
);
GO
CREATE INDEX ix_alarm_types_category ON dbo.alarm_types (category);
GO
-- ---------------------------------------------------------------------
-- 4. Assets: groups, devices, drivers
-- ---------------------------------------------------------------------
CREATE TABLE dbo.device_groups (
  id               bigint IDENTITY(1,1) CONSTRAINT pk_device_groups PRIMARY KEY,
  tenant_id        bigint NOT NULL CONSTRAINT fk_device_groups_tenant_id REFERENCES dbo.tenants(id),
  owner_user_id    bigint,
  vendor_group_id  bigint,
  name             varchar(150) NOT NULL,
  email            varchar(200),
  phone            varchar(30),
  synced_at        datetime2(3),
  created_at       datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  updated_at       datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  deleted_at       datetime2(3),
  CONSTRAINT uq_device_groups_tenant_id UNIQUE (tenant_id, id),
  CONSTRAINT fk_groups_owner FOREIGN KEY (tenant_id, owner_user_id) REFERENCES dbo.users (tenant_id, id)
);
GO
CREATE UNIQUE INDEX uq_groups_vendor ON dbo.device_groups (tenant_id, vendor_group_id) WHERE vendor_group_id IS NOT NULL;
GO
CREATE TABLE dbo.devices (
  id                    bigint IDENTITY(1,1) CONSTRAINT pk_devices PRIMARY KEY,
  tenant_id             bigint NOT NULL CONSTRAINT fk_devices_tenant_id REFERENCES dbo.tenants(id),
  group_id              bigint NOT NULL,
  vendor_vehicle_id     bigint,
  name                  varchar(100) NOT NULL,             -- plate / display name
  terminal_no           varchar(20)  NOT NULL,             -- vendor device ID (11 or 15 digits)
  model_id              integer CONSTRAINT fk_devices_model_id REFERENCES dbo.device_models(id),
  protocol_code         smallint NOT NULL CONSTRAINT fk_devices_protocol_code REFERENCES dbo.protocols(code),
  object_type_id        integer CONSTRAINT fk_devices_object_type_id REFERENCES dbo.object_types(id),
  plate_color           varchar(30),
  sim_number            varchar(30),
  camera_count          smallint NOT NULL DEFAULT 0,
  camera_lines          nvarchar(max) NOT NULL DEFAULT N'[]', -- e.g. [1,2,3,4]
  frame_no              varchar(60),
  remark                varchar(500),
  activated_at          datetime2(3),
  expires_at            datetime2(3),
  insurance_due_at      datetime2(3),
  maintenance_due_at    datetime2(3),
  vendor_created_at     datetime2(3),
  synced_at             datetime2(3),
  created_at            datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  updated_at            datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  deleted_at            datetime2(3),
  CONSTRAINT uq_devices_tenant_id UNIQUE (tenant_id, id),
  CONSTRAINT fk_devices_group FOREIGN KEY (tenant_id, group_id) REFERENCES dbo.device_groups (tenant_id, id),
  CONSTRAINT ck_devices_terminal_no CHECK (LEN(terminal_no) BETWEEN 11 AND 20 AND terminal_no NOT LIKE '%[^0-9A-Za-z]%'),
  CONSTRAINT ck_devices_camera_count CHECK (camera_count BETWEEN 0 AND 16)
);
GO
CREATE UNIQUE INDEX uq_devices_terminal ON dbo.devices (tenant_id, terminal_no) WHERE deleted_at IS NULL;
GO
CREATE UNIQUE INDEX uq_devices_vendor ON dbo.devices (tenant_id, vendor_vehicle_id) WHERE vendor_vehicle_id IS NOT NULL;
GO
CREATE INDEX ix_devices_group ON dbo.devices (tenant_id, group_id) WHERE deleted_at IS NULL;
GO
CREATE INDEX ix_devices_expiry ON dbo.devices (tenant_id, expires_at) WHERE deleted_at IS NULL AND expires_at IS NOT NULL;
GO
CREATE TABLE dbo.drivers (
  id              bigint IDENTITY(1,1) CONSTRAINT pk_drivers PRIMARY KEY,
  tenant_id       bigint NOT NULL CONSTRAINT fk_drivers_tenant_id REFERENCES dbo.tenants(id),
  user_id         bigint,                                   -- set when the driver can sign in
  name            varchar(150) NOT NULL,
  licence_no      varchar(60),
  ic_card_no      varchar(60),                              -- card inserted in the device
  phone           varchar(30),
  gender          char(1) NOT NULL DEFAULT 'U',
  photo_s3_key    varchar(500),
  remark          varchar(500),
  status          varchar(20) NOT NULL DEFAULT 'ACTIVE',
  created_at      datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  updated_at      datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  deleted_at      datetime2(3),
  CONSTRAINT uq_drivers_tenant_id UNIQUE (tenant_id, id),
  CONSTRAINT fk_drivers_user FOREIGN KEY (tenant_id, user_id) REFERENCES dbo.users (tenant_id, id),
  CONSTRAINT ck_drivers_gender CHECK (gender IN ('M','F','U')),
  CONSTRAINT ck_drivers_status CHECK (status IN ('ACTIVE','INACTIVE'))
);
GO
CREATE UNIQUE INDEX uq_drivers_card ON dbo.drivers (tenant_id, ic_card_no) WHERE ic_card_no IS NOT NULL AND deleted_at IS NULL;
GO
-- Which driver drove which device and when (no overlaps per device).
CREATE TABLE dbo.device_driver_assignments (
  id             bigint IDENTITY(1,1) CONSTRAINT pk_device_driver_assignments PRIMARY KEY,
  tenant_id      bigint NOT NULL,
  device_id      bigint NOT NULL,
  driver_id      bigint NOT NULL,
  assigned_from  datetime2(3) NOT NULL,
  assigned_to    datetime2(3),
  source         varchar(20) NOT NULL DEFAULT 'MANUAL',
  created_at     datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT fk_dda_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id),
  CONSTRAINT fk_dda_driver FOREIGN KEY (tenant_id, driver_id) REFERENCES dbo.drivers (tenant_id, id),
  CONSTRAINT ck_dda_source CHECK (source IN ('MANUAL','IC_CARD','VENDOR')),
  CONSTRAINT ck_dda_range CHECK (assigned_to IS NULL OR assigned_to > assigned_from)
);
GO
CREATE INDEX ix_dda_driver ON dbo.device_driver_assignments (tenant_id, driver_id, assigned_from DESC);
GO
-- ---------------------------------------------------------------------
-- 5. Telemetry
-- ---------------------------------------------------------------------
-- Latest known state per device (one row, updated on every poll).
CREATE TABLE dbo.device_latest_state (
  device_id        bigint CONSTRAINT pk_device_latest_state PRIMARY KEY,
  tenant_id        bigint NOT NULL,
  device_time      datetime2(3),
  received_at      datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  lat              float,
  lon              float,
  speed_kmh        real,
  direction_deg    smallint,
  altitude_m       real,
  mileage_km       numeric(12,3),
  status_code      smallint NOT NULL DEFAULT 3,     -- 0 offline,1 driving,2 parked,3 never online,4 expired,5 idling
  acc_on           bit,
  position_mode    smallint,                         -- 0 none,1 GPS,2 WIFI,3 multi base,4 single base
  battery_pct      smallint,
  gsm_signal       smallint,
  network_type     smallint,                         -- 1 2G,2 3G,3 4G
  sensors          nvarchar(max) NOT NULL DEFAULT N'[]', -- temperature, humidity, fuel, load
  active_alarm     varchar(200),
  video_capable    bit NOT NULL DEFAULT (0),
  updated_at       datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT fk_latest_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id) ON DELETE CASCADE,
  CONSTRAINT ck_latest_lat CHECK (lat IS NULL OR lat BETWEEN -90 AND 90),
  CONSTRAINT ck_latest_lon CHECK (lon IS NULL OR lon BETWEEN -180 AND 180),
  CONSTRAINT ck_latest_status CHECK (status_code BETWEEN 0 AND 5),
  CONSTRAINT ck_latest_battery CHECK (battery_pct IS NULL OR battery_pct BETWEEN 0 AND 100)
);
GO
CREATE INDEX ix_latest_tenant_status ON dbo.device_latest_state (tenant_id, status_code);
GO
-- Position history, one row per reported point.
CREATE TABLE dbo.device_positions (
  tenant_id       bigint NOT NULL,
  device_id       bigint NOT NULL,
  device_time     datetime2(3) NOT NULL,
  received_at     datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  lat             float NOT NULL,
  lon             float NOT NULL,
  speed_kmh       real,
  direction_deg   smallint,
  altitude_m      real,
  mileage_km      numeric(12,3),
  acc_on          bit,
  run_state       smallint,                           -- 1 driving, 2 stopped, 3 idling
  position_state  smallint,
  battery_pct     smallint,
  is_backfill     bit NOT NULL DEFAULT (0),
  extra           nvarchar(max),
  CONSTRAINT pk_device_positions PRIMARY KEY (device_id, device_time),
  CONSTRAINT fk_positions_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id),
  CONSTRAINT ck_positions_lat CHECK (lat BETWEEN -90 AND 90),
  CONSTRAINT ck_positions_lon CHECK (lon BETWEEN -180 AND 180)
);
GO
CREATE TABLE dbo.trips (
  id               bigint IDENTITY(1,1) CONSTRAINT pk_trips PRIMARY KEY,
  tenant_id        bigint NOT NULL,
  device_id        bigint NOT NULL,
  driver_id        bigint,
  start_time       datetime2(3) NOT NULL,
  end_time         datetime2(3),
  start_lat        float,
  start_lon        float,
  end_lat          float,
  end_lon          float,
  distance_km      numeric(10,3) NOT NULL DEFAULT 0,
  driving_seconds  integer NOT NULL DEFAULT 0,
  idle_seconds     integer NOT NULL DEFAULT 0,
  max_speed_kmh    real,
  avg_speed_kmh    real,
  stop_count       smallint NOT NULL DEFAULT 0,
  alarm_count      smallint NOT NULL DEFAULT 0,
  created_at       datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT fk_trips_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id),
  CONSTRAINT fk_trips_driver FOREIGN KEY (tenant_id, driver_id) REFERENCES dbo.drivers (tenant_id, id),
  CONSTRAINT uq_trips_device_start UNIQUE (device_id, start_time),
  CONSTRAINT ck_trips_range CHECK (end_time IS NULL OR end_time >= start_time)
);
GO
CREATE INDEX ix_trips_tenant_time ON dbo.trips (tenant_id, start_time DESC);
GO
CREATE INDEX ix_trips_driver_time ON dbo.trips (driver_id, start_time DESC) WHERE driver_id IS NOT NULL;
GO
CREATE TABLE dbo.trip_stops (
  id            bigint IDENTITY(1,1) CONSTRAINT pk_trip_stops PRIMARY KEY,
  trip_id       bigint NOT NULL CONSTRAINT fk_trip_stops_trip_id REFERENCES dbo.trips(id) ON DELETE CASCADE,
  tenant_id     bigint NOT NULL,
  stop_type     varchar(10) NOT NULL,                -- PARKING or IDLING
  start_time    datetime2(3) NOT NULL,
  end_time      datetime2(3),
  lat           float,
  lon           float,
  address       varchar(300),
  CONSTRAINT ck_trip_stops_type CHECK (stop_type IN ('PARKING','IDLING'))
);
GO
CREATE INDEX ix_trip_stops_trip ON dbo.trip_stops (trip_id);
GO
-- ---------------------------------------------------------------------
-- 6. Alarms and AI events (partitioned) + media stored in S3
-- ---------------------------------------------------------------------
CREATE TABLE dbo.alarms (
  id                 bigint IDENTITY(1,1) NOT NULL,
  tenant_id          bigint NOT NULL,
  device_id          bigint NOT NULL,
  driver_id          bigint,
  alarm_type_id      integer NOT NULL CONSTRAINT fk_alarms_alarm_type_id REFERENCES dbo.alarm_types(id),
  vendor_alarm_id    varchar(40) NOT NULL,
  alarm_time         datetime2(3) NOT NULL,
  ended_at           datetime2(3),
  severity           smallint NOT NULL DEFAULT 3,     -- 1 severe,2 moderate,3 general,4 notice
  source             smallint NOT NULL DEFAULT 1,     -- 1 device, 2 platform
  speed_kmh          real,
  lat                float,
  lon                float,
  address            varchar(300),
  duration_seconds   integer,
  media_status       varchar(15) NOT NULL DEFAULT 'PENDING',
  handling_status    varchar(15) NOT NULL DEFAULT 'NEW',
  handling_outcome   varchar(20),
  handled_by         bigint,
  handled_at         datetime2(3),
  rule_id            bigint,
  raw_payload        nvarchar(max),
  ingested_at        datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT pk_alarms PRIMARY KEY (id, alarm_time),
  CONSTRAINT uq_alarms_vendor UNIQUE (tenant_id, vendor_alarm_id, alarm_time),
  CONSTRAINT fk_alarms_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id),
  CONSTRAINT fk_alarms_driver FOREIGN KEY (tenant_id, driver_id) REFERENCES dbo.drivers (tenant_id, id),
  CONSTRAINT fk_alarms_handler FOREIGN KEY (tenant_id, handled_by) REFERENCES dbo.users (tenant_id, id),
  CONSTRAINT ck_alarms_severity CHECK (severity BETWEEN 1 AND 4),
  CONSTRAINT ck_alarms_source CHECK (source IN (1, 2)),
  CONSTRAINT ck_alarms_media CHECK (media_status IN ('PENDING','PARTIAL','COMPLETE','NONE','UNAVAILABLE','FAILED')),
  CONSTRAINT ck_alarms_handling CHECK (handling_status IN ('NEW','ACKNOWLEDGED','IN_PROGRESS','RESOLVED','DISMISSED')),
  CONSTRAINT ck_alarms_outcome CHECK (handling_outcome IS NULL OR handling_outcome IN
     ('DISPATCH_EMERGENCY','DISPATCH_TERMINAL','VOICE_COMMAND','TEST','FALSE_POSITIVE','CONFIRMED_ALARM'))
);
GO
CREATE INDEX ix_alarms_tenant_time ON dbo.alarms (tenant_id, alarm_time DESC);
GO
CREATE INDEX ix_alarms_device_time ON dbo.alarms (device_id, alarm_time DESC);
GO
CREATE INDEX ix_alarms_driver_time ON dbo.alarms (driver_id, alarm_time DESC) WHERE driver_id IS NOT NULL;
GO
CREATE INDEX ix_alarms_type_time ON dbo.alarms (tenant_id, alarm_type_id, alarm_time DESC);
GO
CREATE INDEX ix_alarms_open ON dbo.alarms (tenant_id, alarm_time DESC) WHERE handling_status IN ('NEW','ACKNOWLEDGED','IN_PROGRESS');
GO
CREATE INDEX ix_alarms_media_pending ON dbo.alarms (alarm_time) WHERE media_status IN ('PENDING','PARTIAL');
GO
-- Video clips and detected frames. Binary data is in S3.
CREATE TABLE dbo.alarm_media (
  id               bigint IDENTITY(1,1) CONSTRAINT pk_alarm_media PRIMARY KEY,
  tenant_id        bigint NOT NULL,
  alarm_id         bigint NOT NULL,
  alarm_time       datetime2(3) NOT NULL,
  media_type       varchar(10) NOT NULL,              -- VIDEO or IMAGE
  channel          smallint,
  vendor_url       varchar(1000),                      -- original vendor link (may expire)
  s3_bucket        varchar(100),
  s3_key           varchar(700),
  s3_version_id    varchar(100),
  content_type     varchar(100),
  size_bytes       bigint,
  duration_ms      integer,
  checksum_sha256  char(64),
  status           varchar(15) NOT NULL DEFAULT 'PENDING',
  attempts         smallint NOT NULL DEFAULT 0,
  last_error       varchar(500),
  next_attempt_at  datetime2(3),
  stored_at        datetime2(3),
  created_at       datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  updated_at       datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT fk_alarm_media_alarm FOREIGN KEY (alarm_id, alarm_time) REFERENCES dbo.alarms (id, alarm_time) ON DELETE CASCADE,
  CONSTRAINT ck_alarm_media_type CHECK (media_type IN ('VIDEO','IMAGE')),
  CONSTRAINT ck_alarm_media_status CHECK (status IN ('PENDING','DOWNLOADING','STORED','FAILED','EXPIRED')),
  CONSTRAINT ck_alarm_media_stored CHECK (status <> 'STORED' OR (s3_bucket IS NOT NULL AND s3_key IS NOT NULL AND size_bytes IS NOT NULL))
);
GO
CREATE UNIQUE INDEX uq_alarm_media_s3 ON dbo.alarm_media (s3_bucket, s3_key) WHERE s3_key IS NOT NULL;
GO
CREATE INDEX ix_alarm_media_alarm ON dbo.alarm_media (alarm_id, alarm_time);
GO
CREATE INDEX ix_alarm_media_retry ON dbo.alarm_media (next_attempt_at) WHERE status IN ('PENDING','FAILED');
GO
-- Handling history: every step taken on an alarm.
CREATE TABLE dbo.alarm_actions (
  id               bigint IDENTITY(1,1) CONSTRAINT pk_alarm_actions PRIMARY KEY,
  tenant_id        bigint NOT NULL,
  alarm_id         bigint NOT NULL,
  alarm_time       datetime2(3) NOT NULL,
  action_type      varchar(25) NOT NULL,
  step_no          smallint,                           -- high-priority 5-step closure
  actor_user_id    bigint,
  assignee_user_id bigint,
  note             varchar(1000),
  command_id       bigint,
  is_automatic     bit NOT NULL DEFAULT (0),
  created_at       datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT fk_alarm_actions_alarm FOREIGN KEY (alarm_id, alarm_time) REFERENCES dbo.alarms (id, alarm_time) ON DELETE CASCADE,
  CONSTRAINT fk_alarm_actions_actor FOREIGN KEY (tenant_id, actor_user_id) REFERENCES dbo.users (tenant_id, id),
  CONSTRAINT fk_alarm_actions_assignee FOREIGN KEY (tenant_id, assignee_user_id) REFERENCES dbo.users (tenant_id, id),
  CONSTRAINT ck_alarm_actions_type CHECK (action_type IN
     ('ACKNOWLEDGE','ASSIGN','DISPATCH_EMERGENCY','DISPATCH_TERMINAL','VOICE_COMMAND','TEST',
      'FALSE_POSITIVE','CONFIRMED_ALARM','COMMENT','HIGH_PRIORITY_STEP','CLOSE','REOPEN')),
  CONSTRAINT ck_alarm_actions_step CHECK (step_no IS NULL OR step_no BETWEEN 1 AND 5)
);
GO
CREATE INDEX ix_alarm_actions_alarm ON dbo.alarm_actions (alarm_id, alarm_time, created_at);
GO
-- Alarm linkage rules: hide / display only / process / high priority.
CREATE TABLE dbo.alarm_rules (
  id              bigint IDENTITY(1,1) CONSTRAINT pk_alarm_rules PRIMARY KEY,
  tenant_id       bigint NOT NULL CONSTRAINT fk_alarm_rules_tenant_id REFERENCES dbo.tenants(id),
  name            varchar(120) NOT NULL,
  handling_mode   varchar(15) NOT NULL,
  process_mode    varchar(10),
  auto_outcome    varchar(20),
  popup_enabled   bit NOT NULL DEFAULT (1),
  notify_enabled  bit NOT NULL DEFAULT (1),
  sound_enabled   bit NOT NULL DEFAULT (1),
  group_id        bigint,                              -- NULL = applies to every device
  priority        smallint NOT NULL DEFAULT 100,
  enabled         bit NOT NULL DEFAULT (1),
  created_at      datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  updated_at      datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT uq_alarm_rules_tenant_id UNIQUE (tenant_id, id),
  CONSTRAINT uq_alarm_rules_name UNIQUE (tenant_id, name),
  CONSTRAINT fk_alarm_rules_group FOREIGN KEY (tenant_id, group_id) REFERENCES dbo.device_groups (tenant_id, id),
  CONSTRAINT ck_alarm_rules_mode CHECK (handling_mode IN ('HIDE','DISPLAY_ONLY','PROCESS','HIGH_PRIORITY')),
  CONSTRAINT ck_alarm_rules_process CHECK (
     (handling_mode = 'PROCESS' AND process_mode IS NOT NULL AND process_mode IN ('AUTO','MANUAL')) OR
     (handling_mode <> 'PROCESS' AND process_mode IS NULL)),
  CONSTRAINT ck_alarm_rules_auto CHECK (auto_outcome IS NULL OR COALESCE(process_mode, '') = 'AUTO')
);

GO
CREATE TABLE dbo.alarm_rule_types (
  rule_id        bigint  NOT NULL CONSTRAINT fk_alarm_rule_types_rule_id REFERENCES dbo.alarm_rules(id) ON DELETE CASCADE,
  alarm_type_id  integer NOT NULL CONSTRAINT fk_alarm_rule_types_alarm_type_id REFERENCES dbo.alarm_types(id),
  CONSTRAINT pk_alarm_rule_types PRIMARY KEY (rule_id, alarm_type_id)
);
GO
CREATE INDEX ix_alarm_rule_types_type ON dbo.alarm_rule_types (alarm_type_id);
GO
-- ---------------------------------------------------------------------
-- 7. Remote commands (vendor section 8) with audit trail
-- ---------------------------------------------------------------------
CREATE TABLE dbo.commands (
  id               bigint IDENTITY(1,1) CONSTRAINT pk_commands PRIMARY KEY,
  tenant_id        bigint NOT NULL,
  requested_by     bigint,
  command_type     varchar(40) NOT NULL,              -- e.g. INSTANT_SHOT, OVERSPEED_SET, OIL_ELECTRIC_SET
  vendor_endpoint  varchar(100) NOT NULL,
  payload          nvarchar(max) NOT NULL DEFAULT N'[]',
  target_count     integer NOT NULL DEFAULT 0,
  status           varchar(10) NOT NULL DEFAULT 'PENDING',
  created_at       datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  completed_at     datetime2(3),
  CONSTRAINT uq_commands_tenant_id UNIQUE (tenant_id, id),
  CONSTRAINT fk_commands_user FOREIGN KEY (tenant_id, requested_by) REFERENCES dbo.users (tenant_id, id),
  CONSTRAINT ck_commands_status CHECK (status IN ('PENDING','SENT','PARTIAL','SUCCESS','FAILED')),
  CONSTRAINT ck_commands_targets CHECK (target_count BETWEEN 0 AND 1000)
);
GO
CREATE INDEX ix_commands_tenant_time ON dbo.commands (tenant_id, created_at DESC);
GO
CREATE INDEX ix_commands_type ON dbo.commands (tenant_id, command_type, created_at DESC);
GO
CREATE TABLE dbo.command_targets (
  id                 bigint IDENTITY(1,1) CONSTRAINT pk_command_targets PRIMARY KEY,
  tenant_id          bigint NOT NULL,
  command_id         bigint NOT NULL,
  device_id          bigint NOT NULL,
  terminal_no        varchar(20) NOT NULL,
  vendor_command_no  varchar(64),
  status             varchar(10) NOT NULL DEFAULT 'QUEUED',
  fail_reason        varchar(200),
  result             nvarchar(max),
  poll_attempts      smallint NOT NULL DEFAULT 0,
  sent_at            datetime2(3),
  finished_at        datetime2(3),
  CONSTRAINT fk_cmd_targets_cmd FOREIGN KEY (tenant_id, command_id) REFERENCES dbo.commands (tenant_id, id) ON DELETE CASCADE,
  CONSTRAINT fk_cmd_targets_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id),
  CONSTRAINT ck_cmd_targets_status CHECK (status IN ('QUEUED','SENT','SUCCESS','FAILED','TIMEOUT'))
);
GO
CREATE INDEX ix_cmd_targets_command ON dbo.command_targets (command_id);
GO
CREATE INDEX ix_cmd_targets_device ON dbo.command_targets (device_id, sent_at DESC);
GO
CREATE INDEX ix_cmd_targets_vendor_no ON dbo.command_targets (vendor_command_no) WHERE vendor_command_no IS NOT NULL;
GO
CREATE INDEX ix_cmd_targets_open ON dbo.command_targets (sent_at) WHERE status IN ('QUEUED','SENT');
GO
ALTER TABLE dbo.alarm_actions
  ADD CONSTRAINT fk_alarm_actions_command FOREIGN KEY (command_id) REFERENCES dbo.commands (id);
GO

-- ---------------------------------------------------------------------
-- 8. Video recording export (vendor FTP upload -> our S3)
-- ---------------------------------------------------------------------
CREATE TABLE dbo.video_export_jobs (
  id              bigint IDENTITY(1,1) CONSTRAINT pk_video_export_jobs PRIMARY KEY,
  tenant_id       bigint NOT NULL,
  device_id       bigint NOT NULL,
  requested_by    bigint,
  channel         smallint NOT NULL,
  start_time      datetime2(3) NOT NULL,
  end_time        datetime2(3) NOT NULL,
  data_type       smallint NOT NULL DEFAULT 0,       -- 0 audio+video, 1 audio, 2 video
  stream_type     smallint NOT NULL DEFAULT 1,       -- 1 main, 2 sub
  vendor_uuid     varchar(64),
  status          varchar(12) NOT NULL DEFAULT 'REQUESTED',
  vendor_url      varchar(1000),
  s3_bucket       varchar(100),
  s3_key          varchar(700),
  size_bytes      bigint,
  error           varchar(500),
  created_at      datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  ready_at        datetime2(3),
  expires_at      datetime2(3),
  CONSTRAINT fk_video_jobs_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id),
  CONSTRAINT fk_video_jobs_user FOREIGN KEY (tenant_id, requested_by) REFERENCES dbo.users (tenant_id, id),
  CONSTRAINT ck_video_jobs_range CHECK (end_time > start_time),
  CONSTRAINT ck_video_jobs_data_type CHECK (data_type IN (0, 1, 2)),
  CONSTRAINT ck_video_jobs_stream CHECK (stream_type IN (1, 2)),
  CONSTRAINT ck_video_jobs_status CHECK (status IN ('REQUESTED','UPLOADING','READY','COPYING','STORED','FAILED','EXPIRED'))
);
GO
CREATE INDEX ix_video_jobs_tenant_time ON dbo.video_export_jobs (tenant_id, created_at DESC);
GO
CREATE INDEX ix_video_jobs_open ON dbo.video_export_jobs (created_at) WHERE status IN ('REQUESTED','UPLOADING','READY','COPYING');
GO
CREATE UNIQUE INDEX uq_video_jobs_vendor_uuid ON dbo.video_export_jobs (vendor_uuid) WHERE vendor_uuid IS NOT NULL;
GO
-- ---------------------------------------------------------------------
-- 9. Geofences
-- ---------------------------------------------------------------------
CREATE TABLE dbo.custom_voices (
  id               bigint IDENTITY(1,1) CONSTRAINT pk_custom_voices PRIMARY KEY,
  tenant_id        bigint NOT NULL CONSTRAINT fk_custom_voices_tenant_id REFERENCES dbo.tenants(id),
  vendor_voice_id  bigint,
  name             varchar(120) NOT NULL,
  s3_key           varchar(700),
  vendor_path      varchar(500),
  file_size_mb     numeric(8,2),
  source           varchar(10) NOT NULL DEFAULT 'UPLOAD',
  created_at       datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT uq_custom_voices_tenant_id UNIQUE (tenant_id, id),
  CONSTRAINT ck_custom_voices_source CHECK (source IN ('UPLOAD','RECORD','VENDOR'))
);
GO
CREATE UNIQUE INDEX uq_custom_voices_vendor ON dbo.custom_voices (tenant_id, vendor_voice_id) WHERE vendor_voice_id IS NOT NULL;
GO
CREATE TABLE dbo.geofences (
  id              bigint IDENTITY(1,1) CONSTRAINT pk_geofences PRIMARY KEY,
  tenant_id       bigint NOT NULL CONSTRAINT fk_geofences_tenant_id REFERENCES dbo.tenants(id),
  vendor_path_id  bigint,
  name            varchar(150) NOT NULL,
  shape_type      varchar(10) NOT NULL,               -- AREA, LINE or POINT
  color           varchar(9) NOT NULL DEFAULT '#1e90ff',
  area_type       smallint NOT NULL DEFAULT 0,        -- 0 other,1 office,2 factory,3 parking,4 residential,5 repair,6 gas,7 toll,8 logistics,9 mining
  geom            geography,
  enabled         bit NOT NULL DEFAULT (1),
  created_by      bigint,
  created_at      datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  updated_at      datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  deleted_at      datetime2(3),
  CONSTRAINT uq_geofences_tenant_id UNIQUE (tenant_id, id),
  CONSTRAINT fk_geofences_user FOREIGN KEY (tenant_id, created_by) REFERENCES dbo.users (tenant_id, id),
  CONSTRAINT ck_geofences_shape CHECK (shape_type IN ('AREA','LINE','POINT')),
  CONSTRAINT ck_geofences_area_type CHECK (area_type BETWEEN 0 AND 9)
);
GO
CREATE UNIQUE INDEX uq_geofences_vendor ON dbo.geofences (tenant_id, vendor_path_id) WHERE vendor_path_id IS NOT NULL;
GO
CREATE INDEX ix_geofences_tenant ON dbo.geofences (tenant_id) WHERE deleted_at IS NULL;
GO
CREATE TABLE dbo.geofence_points (
  geofence_id  bigint   NOT NULL CONSTRAINT fk_geofence_points_geofence_id REFERENCES dbo.geofences(id) ON DELETE CASCADE,
  seq          smallint NOT NULL,
  lon          float NOT NULL,
  lat          float NOT NULL,
  CONSTRAINT pk_geofence_points PRIMARY KEY (geofence_id, seq),
  CONSTRAINT ck_geofence_points_lat CHECK (lat BETWEEN -90 AND 90),
  CONSTRAINT ck_geofence_points_lon CHECK (lon BETWEEN -180 AND 180)
);

GO
-- rule_type follows the vendor: 1 line overspeed, 2 line offset, 3 area detection,
-- 5 route completion, 14 area overspeed.
CREATE TABLE dbo.geofence_rules (
  id                  bigint IDENTITY(1,1) CONSTRAINT pk_geofence_rules PRIMARY KEY,
  geofence_id         bigint   NOT NULL CONSTRAINT fk_geofence_rules_geofence_id REFERENCES dbo.geofences(id) ON DELETE CASCADE,
  rule_type           smallint NOT NULL,
  no_exit_or_entry    smallint,                       -- rule 3: 0 no exit, 1 no entry
  offset_meters       integer,                         -- rule 2
  max_speed_kmh       smallint,                        -- rule 1
  area_speed_kmh      smallint,                        -- rule 14
  window_from         time,                            -- rule 14
  window_to           time,
  completion_pct      smallint,                        -- rule 5
  CONSTRAINT uq_geofence_rules UNIQUE (geofence_id, rule_type),
  CONSTRAINT ck_geofence_rule_type CHECK (rule_type IN (1, 2, 3, 5, 14)),
  CONSTRAINT ck_geofence_rule_3 CHECK (rule_type <> 3 OR COALESCE(no_exit_or_entry, -1) IN (0, 1)),
  CONSTRAINT ck_geofence_rule_2 CHECK (rule_type <> 2 OR COALESCE(offset_meters, 0) > 0),
  CONSTRAINT ck_geofence_rule_1 CHECK (rule_type <> 1 OR COALESCE(max_speed_kmh, 0) > 0),
  CONSTRAINT ck_geofence_rule_14 CHECK (rule_type <> 14 OR (COALESCE(area_speed_kmh, 0) > 0 AND window_from IS NOT NULL AND window_to IS NOT NULL)),
  CONSTRAINT ck_geofence_rule_5 CHECK (rule_type <> 5 OR COALESCE(completion_pct, -1) BETWEEN 0 AND 100)
);

GO
CREATE TABLE dbo.geofence_bindings (
  geofence_id  bigint NOT NULL CONSTRAINT fk_geofence_bindings_geofence_id REFERENCES dbo.geofences(id) ON DELETE CASCADE,
  target_type  varchar(10) NOT NULL,
  target_id    bigint NOT NULL,
  CONSTRAINT pk_geofence_bindings PRIMARY KEY (geofence_id, target_type, target_id),
  CONSTRAINT ck_geofence_bindings_type CHECK (target_type IN ('GROUP','DEVICE'))
);
GO
CREATE INDEX ix_geofence_bindings_target ON dbo.geofence_bindings (target_type, target_id);
GO
CREATE TABLE dbo.geofence_reminders (
  id             bigint IDENTITY(1,1) CONSTRAINT pk_geofence_reminders PRIMARY KEY,
  geofence_id    bigint   NOT NULL CONSTRAINT fk_geofence_reminders_geofence_id REFERENCES dbo.geofences(id) ON DELETE CASCADE,
  rule_type      smallint NOT NULL,
  display_usage  smallint NOT NULL,                   -- 8 TTS, 32 custom voice
  tts_text       varchar(300),
  play_count     smallint NOT NULL DEFAULT 1,
  voice_id       bigint CONSTRAINT fk_geofence_reminders_voice_id REFERENCES dbo.custom_voices(id),
  CONSTRAINT uq_geofence_reminders UNIQUE (geofence_id, rule_type),
  CONSTRAINT ck_geofence_reminders_usage CHECK (display_usage IN (8, 32)),
  CONSTRAINT ck_geofence_reminders_content CHECK (
     (display_usage = 8 AND tts_text IS NOT NULL) OR (display_usage = 32 AND voice_id IS NOT NULL)),
  CONSTRAINT ck_geofence_reminders_count CHECK (play_count BETWEEN 1 AND 10)
);

GO
CREATE TABLE dbo.geofence_events (
  id            bigint IDENTITY(1,1),
  tenant_id     bigint NOT NULL,
  geofence_id   bigint NOT NULL,
  device_id     bigint NOT NULL,
  event_type    varchar(15) NOT NULL,
  event_time    datetime2(3) NOT NULL,
  lat           float,
  lon           float,
  speed_kmh     real,
  duration_sec  integer,
  CONSTRAINT pk_geofence_events PRIMARY KEY (id, event_time),
  CONSTRAINT fk_gf_events_geofence FOREIGN KEY (tenant_id, geofence_id) REFERENCES dbo.geofences (tenant_id, id),
  CONSTRAINT fk_gf_events_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id),
  CONSTRAINT ck_gf_events_type CHECK (event_type IN ('ENTER','EXIT','OVERSPEED','OFFSET','INCOMPLETE'))
);
GO
CREATE INDEX ix_gf_events_geofence ON dbo.geofence_events (geofence_id, event_time DESC);
GO
CREATE INDEX ix_gf_events_device ON dbo.geofence_events (device_id, event_time DESC);
GO
-- ---------------------------------------------------------------------
-- 10. Scoring and daily statistics (computed by Python jobs)
-- ---------------------------------------------------------------------
CREATE TABLE dbo.device_daily_stats (
  tenant_id        bigint NOT NULL,
  device_id        bigint NOT NULL,
  stat_date        date   NOT NULL,
  distance_km      numeric(10,3) NOT NULL DEFAULT 0,
  driving_seconds  integer NOT NULL DEFAULT 0,
  idle_seconds     integer NOT NULL DEFAULT 0,
  parked_seconds   integer NOT NULL DEFAULT 0,
  trip_count       smallint NOT NULL DEFAULT 0,
  max_speed_kmh    real,
  alarm_count      integer NOT NULL DEFAULT 0,
  severe_alarm_count integer NOT NULL DEFAULT 0,
  computed_at      datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT pk_device_daily_stats PRIMARY KEY (device_id, stat_date),
  CONSTRAINT fk_dds_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id)
);
GO
CREATE INDEX ix_dds_tenant_date ON dbo.device_daily_stats (tenant_id, stat_date DESC);
GO
CREATE TABLE dbo.driver_daily_scores (
  tenant_id            bigint NOT NULL,
  driver_id            bigint NOT NULL,
  score_date           date   NOT NULL,
  distance_km          numeric(10,3) NOT NULL DEFAULT 0,
  driving_seconds      integer NOT NULL DEFAULT 0,
  night_driving_seconds integer NOT NULL DEFAULT 0,
  alarm_count          integer NOT NULL DEFAULT 0,
  severe_alarm_count   integer NOT NULL DEFAULT 0,
  overspeed_count      integer NOT NULL DEFAULT 0,
  score                numeric(5,2) NOT NULL,
  score_version        smallint NOT NULL DEFAULT 1,
  computed_at          datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT pk_driver_daily_scores PRIMARY KEY (driver_id, score_date),
  CONSTRAINT fk_dds_driver FOREIGN KEY (tenant_id, driver_id) REFERENCES dbo.drivers (tenant_id, id),
  CONSTRAINT ck_driver_scores_range CHECK (score BETWEEN 0 AND 100)
);
GO
CREATE INDEX ix_driver_scores_tenant_date ON dbo.driver_daily_scores (tenant_id, score_date DESC, score DESC);
GO
-- ---------------------------------------------------------------------
-- 11. Notifications and reminders
-- ---------------------------------------------------------------------
CREATE TABLE dbo.push_tokens (
  id            bigint IDENTITY(1,1) CONSTRAINT pk_push_tokens PRIMARY KEY,
  tenant_id     bigint NOT NULL,
  user_id       bigint NOT NULL,
  platform      varchar(10) NOT NULL,
  token         varchar(500) NOT NULL,
  locale        varchar(10),
  active        bit NOT NULL DEFAULT (1),
  last_seen_at  datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  created_at    datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT fk_push_user FOREIGN KEY (tenant_id, user_id) REFERENCES dbo.users (tenant_id, id) ON DELETE CASCADE,
  CONSTRAINT uq_push_token UNIQUE (token),
  CONSTRAINT ck_push_platform CHECK (platform IN ('ANDROID','IOS','WEB'))
);
GO
CREATE INDEX ix_push_user ON dbo.push_tokens (user_id) WHERE active = 1;
GO
CREATE TABLE dbo.notifications (
  id            bigint IDENTITY(1,1) CONSTRAINT pk_notifications PRIMARY KEY,
  tenant_id     bigint NOT NULL,
  user_id       bigint NOT NULL,
  type          varchar(30) NOT NULL,                 -- ALARM, GEOFENCE, EXPIRY, MAINTENANCE, COMMAND, SYSTEM
  severity      smallint NOT NULL DEFAULT 3,
  title         varchar(200) NOT NULL,
  body          varchar(1000),
  payload       nvarchar(max) NOT NULL DEFAULT N'[]',
  ref_type      varchar(30),
  ref_id        varchar(60),
  channel       varchar(10) NOT NULL DEFAULT 'PUSH',
  delivery      varchar(10) NOT NULL DEFAULT 'PENDING',
  attempts      smallint NOT NULL DEFAULT 0,
  created_at    datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  sent_at       datetime2(3),
  read_at       datetime2(3),
  CONSTRAINT fk_notifications_user FOREIGN KEY (tenant_id, user_id) REFERENCES dbo.users (tenant_id, id) ON DELETE CASCADE,
  CONSTRAINT ck_notifications_channel CHECK (channel IN ('PUSH','EMAIL','SMS','INAPP')),
  CONSTRAINT ck_notifications_delivery CHECK (delivery IN ('PENDING','SENT','FAILED','SKIPPED')),
  CONSTRAINT ck_notifications_severity CHECK (severity BETWEEN 1 AND 4)
);
GO
CREATE INDEX ix_notifications_user_unread ON dbo.notifications (user_id, created_at DESC) WHERE read_at IS NULL;
GO
CREATE INDEX ix_notifications_pending ON dbo.notifications (created_at) WHERE delivery = 'PENDING';
GO
CREATE TABLE dbo.maintenance_reminders (
  id               bigint IDENTITY(1,1) CONSTRAINT pk_maintenance_reminders PRIMARY KEY,
  tenant_id        bigint NOT NULL,
  device_id        bigint NOT NULL,
  reminder_type    varchar(15) NOT NULL,
  due_date         date,
  due_mileage_km   numeric(12,1),
  status           varchar(10) NOT NULL DEFAULT 'OPEN',
  notified_at      datetime2(3),
  completed_at     datetime2(3),
  created_at       datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT fk_maint_device FOREIGN KEY (tenant_id, device_id) REFERENCES dbo.devices (tenant_id, id),
  CONSTRAINT ck_maint_type CHECK (reminder_type IN ('INSURANCE','SERVICE','MILEAGE','SERVICE_EXPIRY')),
  CONSTRAINT ck_maint_status CHECK (status IN ('OPEN','NOTIFIED','DONE','CANCELLED')),
  CONSTRAINT ck_maint_due CHECK (due_date IS NOT NULL OR due_mileage_km IS NOT NULL)
);
GO
CREATE INDEX ix_maint_open ON dbo.maintenance_reminders (tenant_id, due_date) WHERE status IN ('OPEN','NOTIFIED');
GO
-- ---------------------------------------------------------------------
-- 12. Reports
-- ---------------------------------------------------------------------
CREATE TABLE dbo.report_schedules (
  id            bigint IDENTITY(1,1) CONSTRAINT pk_report_schedules PRIMARY KEY,
  tenant_id     bigint NOT NULL,
  created_by    bigint,
  name          varchar(150) NOT NULL,
  report_type   varchar(40) NOT NULL,
  params        nvarchar(max) NOT NULL DEFAULT N'[]',
  format        varchar(5) NOT NULL DEFAULT 'PDF',
  cron_expr     varchar(60) NOT NULL,
  recipients    nvarchar(max) NOT NULL DEFAULT N'[]',
  enabled       bit NOT NULL DEFAULT (1),
  last_run_at   datetime2(3),
  created_at    datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  updated_at    datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT uq_report_schedules_tenant_id UNIQUE (tenant_id, id),
  CONSTRAINT fk_report_schedules_user FOREIGN KEY (tenant_id, created_by) REFERENCES dbo.users (tenant_id, id),
  CONSTRAINT ck_report_schedules_format CHECK (format IN ('PDF','XLSX','CSV'))
);

GO
CREATE TABLE dbo.report_jobs (
  id            bigint IDENTITY(1,1) CONSTRAINT pk_report_jobs PRIMARY KEY,
  tenant_id     bigint NOT NULL,
  schedule_id   bigint,
  requested_by  bigint,
  report_type   varchar(40) NOT NULL,
  params        nvarchar(max) NOT NULL DEFAULT N'[]',
  format        varchar(5) NOT NULL DEFAULT 'PDF',
  status        varchar(10) NOT NULL DEFAULT 'QUEUED',
  s3_bucket     varchar(100),
  s3_key        varchar(700),
  size_bytes    bigint,
  error         varchar(500),
  created_at    datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  started_at    datetime2(3),
  completed_at  datetime2(3),
  expires_at    datetime2(3),
  CONSTRAINT fk_report_jobs_schedule FOREIGN KEY (schedule_id) REFERENCES dbo.report_schedules (id) ON DELETE SET NULL,
  CONSTRAINT fk_report_jobs_user FOREIGN KEY (tenant_id, requested_by) REFERENCES dbo.users (tenant_id, id),
  CONSTRAINT ck_report_jobs_format CHECK (format IN ('PDF','XLSX','CSV')),
  CONSTRAINT ck_report_jobs_status CHECK (status IN ('QUEUED','RUNNING','DONE','FAILED'))
);
GO
CREATE INDEX ix_report_jobs_tenant_time ON dbo.report_jobs (tenant_id, created_at DESC);
GO
CREATE INDEX ix_report_jobs_open ON dbo.report_jobs (created_at) WHERE status IN ('QUEUED','RUNNING');
GO
-- ---------------------------------------------------------------------
-- 13. Ingestion control (vendor polling state)
-- ---------------------------------------------------------------------
CREATE TABLE dbo.ingestion_cursors (
  tenant_id            bigint NOT NULL,
  vendor_account_id    bigint NOT NULL,
  stream               varchar(20) NOT NULL,
  last_success_at      datetime2(3),
  watermark_time       datetime2(3),                    -- everything up to here has been ingested
  last_status          varchar(10) NOT NULL DEFAULT 'IDLE',
  last_error           varchar(500),
  consecutive_failures integer NOT NULL DEFAULT 0,
  next_run_at          datetime2(3),
  lease_owner          varchar(100),
  lease_until          datetime2(3),
  updated_at           datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT pk_ingestion_cursors PRIMARY KEY (vendor_account_id, stream),
  CONSTRAINT fk_cursors_account FOREIGN KEY (tenant_id, vendor_account_id) REFERENCES dbo.vendor_accounts (tenant_id, id) ON DELETE CASCADE,
  CONSTRAINT ck_cursors_stream CHECK (stream IN ('ASSETS','POSITIONS','ALARMS','MULTIMEDIA','REFERENCE','REPORTS')),
  CONSTRAINT ck_cursors_status CHECK (last_status IN ('IDLE','RUNNING','OK','FAILED'))
);
GO
CREATE INDEX ix_cursors_due ON dbo.ingestion_cursors (next_run_at) WHERE last_status <> 'RUNNING';
GO
CREATE TABLE dbo.ingestion_runs (
  id                 bigint IDENTITY(1,1) CONSTRAINT pk_ingestion_runs PRIMARY KEY,
  tenant_id          bigint NOT NULL,
  vendor_account_id  bigint NOT NULL,
  stream             varchar(20) NOT NULL,
  started_at         datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  finished_at        datetime2(3),
  status             varchar(10) NOT NULL DEFAULT 'RUNNING',
  records_read       integer NOT NULL DEFAULT 0,
  records_new        integer NOT NULL DEFAULT 0,
  http_status        smallint,
  vendor_code        smallint,                          -- vendor response code (200, 503, ...)
  error              varchar(500),
  CONSTRAINT fk_runs_account FOREIGN KEY (tenant_id, vendor_account_id) REFERENCES dbo.vendor_accounts (tenant_id, id) ON DELETE CASCADE,
  CONSTRAINT ck_runs_status CHECK (status IN ('RUNNING','OK','FAILED','PARTIAL'))
);
GO
CREATE INDEX ix_runs_account_time ON dbo.ingestion_runs (vendor_account_id, started_at DESC);
GO
-- ---------------------------------------------------------------------
-- 14. Audit log (partitioned, append only)
-- ---------------------------------------------------------------------
CREATE TABLE dbo.audit_log (
  id             bigint IDENTITY(1,1),
  tenant_id      bigint,
  actor_user_id  bigint,
  action         varchar(60) NOT NULL,
  entity_type    varchar(40),
  entity_id      varchar(60),
  before_data    nvarchar(max),
  after_data     nvarchar(max),
  ip_address     varchar(45),
  user_agent     varchar(300),
  request_id     varchar(64),
  occurred_at    datetime2(3) NOT NULL DEFAULT SYSUTCDATETIME(),
  CONSTRAINT pk_audit_log PRIMARY KEY (id, occurred_at)
);
GO
CREATE INDEX ix_audit_tenant_time ON dbo.audit_log (tenant_id, occurred_at DESC);
GO
CREATE INDEX ix_audit_entity ON dbo.audit_log (entity_type, entity_id, occurred_at DESC);
GO
CREATE INDEX ix_audit_actor ON dbo.audit_log (actor_user_id, occurred_at DESC);
GO
-- ---------------------------------------------------------------------
-- 15. Seed reference data
-- ---------------------------------------------------------------------
GO

/* Reference data from the PostgreSQL V1 converted to idempotent T-SQL. */
IF NOT EXISTS (SELECT 1 FROM dbo.protocols WHERE code=1)
    INSERT INTO dbo.protocols(code,name) VALUES (1,'808'),(2,'GT06'),(3,'V3');
IF NOT EXISTS (SELECT 1 FROM dbo.roles WHERE code='ADMIN')
    INSERT INTO dbo.roles(code,description) VALUES
    ('ADMIN','Full tenant administration'),('MANAGER','Fleet manager'),
    ('OPERATOR','Operations user'),('DRIVER','Driver');
IF NOT EXISTS (SELECT 1 FROM dbo.permissions WHERE code='device.read')
    INSERT INTO dbo.permissions(code,description) VALUES
    ('device.read','Read devices'),('video.live','View live video'),('track.read','Read track history'),
    ('video.playback','Play historical video'),('geofence.manage','Manage geofences'),
    ('own.data.read','Read own trips and scores'),('group.write','Manage groups'),
    ('driver.manage','Manage drivers'),('renewal.manage','Manage renewals'),
    ('command.send','Send device commands'),('command.critical','Send critical commands'),
    ('report.read','Read reports'),('report.schedule','Schedule reports'),
    ('alarm.read','Read alarms'),('alarm.handle','Handle alarms'),('alarm.rule.manage','Manage alarm rules'),
    ('user.manage','Manage users'),('menu.manage','Manage menus');
GO
