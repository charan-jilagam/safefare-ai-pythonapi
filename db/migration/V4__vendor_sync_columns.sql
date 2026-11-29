/*
  Columns needed to store vendor device data (API_EN.pdf 1.1/1.4/1.5/1.8) without loss.
  Driver fields are saved on the vendor device record. The vendor "serviceCode" is documented as an
  APP login password and is deliberately NOT stored.
  All new columns are nullable, so existing rows are unaffected.
*/
ALTER TABLE dbo.devices ADD
    driving_license   varchar(60)  NULL,
    driver_name       varchar(150) NULL,
    driver_card       varchar(60)  NULL,
    driver_phone      varchar(30)  NULL,
    driver_gender     smallint     NULL,   -- vendor: 0 male, 1 female
    driver_remark     varchar(500) NULL,
    vendor_updated_at datetime2(3) NULL;   -- vendor updateTime
GO

ALTER TABLE dbo.devices ADD CONSTRAINT ck_devices_driver_gender CHECK (driver_gender IS NULL OR driver_gender IN (0, 1));
GO

/* Vendor IDs are unique per tenant, so a tenant may only have one active vendor account. */
CREATE UNIQUE INDEX uq_vendor_accounts_tenant_active ON dbo.vendor_accounts (tenant_id) WHERE status = 'ACTIVE';
GO
