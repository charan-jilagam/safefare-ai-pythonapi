/*
  Seed data only (no DDL). Idempotent.
  - Sensor type 5, Alcohol Sensor, read by GET /api/v1/devices/{deviceId}/sensors/alcohol.
    Readings are stored in dbo.sensor like every other type: sensor_data "1" = alcohol detected, "0" = not detected.
  An existing row with id 5 is left unchanged.
*/
INSERT INTO dbo.sensor_types (sensor_sub_id, sensor_name, description)
SELECT 5, 'Alcohol Sensor', 'Detects alcohol presence in the bus driver monitoring system'
WHERE NOT EXISTS (SELECT 1 FROM dbo.sensor_types WHERE sensor_sub_id = 5);
GO
