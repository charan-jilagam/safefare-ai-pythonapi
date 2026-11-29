/*
  SafeFare V2 sample data for Microsoft SQL Server
  Dev/test only: applied by Flyway only when classpath:db/sample is an enabled location.
  Flyway wraps the script in a transaction, so it has no transaction handling of its own.
  Creates at least 3 sample rows in every V1 table. V1's seeded protocols, roles,
  and permissions are reused rather than duplicated. This is demo data only.
  Run once on a clean database. Do not run against production data.
*/
SET NOCOUNT ON;

  /* 1. Tenants */
  INSERT dbo.tenants(code,name,status,s3_prefix,timezone)
  VALUES ('DEMO-TENANT-01','SafeFare Demo Transport','ACTIVE','safefare/demo-01/','Asia/Kolkata'),
         ('DEMO-TENANT-02','SafeFare Demo Logistics','ACTIVE','safefare/demo-02/','Asia/Kolkata'),
         ('DEMO-TENANT-03','SafeFare Demo Bus Services','ACTIVE','safefare/demo-03/','Asia/Kolkata');
  DECLARE @T1 bigint;
  SELECT @T1 = id FROM dbo.tenants WHERE code='DEMO-TENANT-01';
  DECLARE @T2 bigint;
  SELECT @T2 = id FROM dbo.tenants WHERE code='DEMO-TENANT-02';
  DECLARE @T3 bigint;
  SELECT @T3 = id FROM dbo.tenants WHERE code='DEMO-TENANT-03';

  /* 2. Vendor accounts */
  INSERT dbo.vendor_accounts(tenant_id,name,base_url,api_version,secret_ref,status,positions_interval_sec,alarms_interval_sec,max_requests_per_min)
  VALUES (@T1,'Demo GPS Vendor','https://example.invalid/api','1.0','demo/safefare/vendor-01','ACTIVE',30,60,60),
         (@T2,'Demo Fleet Vendor','https://example.invalid/api','1.0','demo/safefare/vendor-02','ACTIVE',30,60,60),
         (@T3,'Demo Bus Vendor','https://example.invalid/api','1.0','demo/safefare/vendor-03','ACTIVE',30,60,60);
  DECLARE @VA1 bigint;
  SELECT @VA1 = id FROM dbo.vendor_accounts WHERE tenant_id=@T1 AND name='Demo GPS Vendor';
  DECLARE @VA2 bigint;
  SELECT @VA2 = id FROM dbo.vendor_accounts WHERE tenant_id=@T2 AND name='Demo Fleet Vendor';
  DECLARE @VA3 bigint;
  SELECT @VA3 = id FROM dbo.vendor_accounts WHERE tenant_id=@T3 AND name='Demo Bus Vendor';

  /* 3. Roles and permissions are seeded by V1: verify expected reference rows. */
  IF (SELECT COUNT(*) FROM dbo.roles WHERE code IN ('ADMIN','MANAGER','OPERATOR','DRIVER')) < 4
      THROW 50001, 'V1 role seed data is missing. Run V1 before V2.', 1;
  IF (SELECT COUNT(*) FROM dbo.permissions WHERE code IN ('device.read','alarm.read','report.read')) < 3
      THROW 50002, 'V1 permission seed data is missing. Run V1 before V2.', 1;
  DECLARE @RAdmin bigint;
  SELECT @RAdmin = role_id FROM dbo.roles WHERE code='ADMIN';
  DECLARE @RManager bigint;
  SELECT @RManager = role_id FROM dbo.roles WHERE code='MANAGER';
  DECLARE @ROperator bigint;
  SELECT @ROperator = role_id FROM dbo.roles WHERE code='OPERATOR';

  INSERT dbo.role_permissions(role_id,permission_code)
  VALUES (@RAdmin,'device.read'),(@RManager,'alarm.read'),(@ROperator,'report.read');

  /* 4. Users */
  INSERT dbo.users(tenant_id,email,phone,display_name,password_hash,role_id,status,locale,timezone,mfa_enabled)
  VALUES (@T1,'admin.demo01@safefare.example','+919000000101','Demo Tenant Admin','DEMO_HASH_NOT_FOR_AUTH',@RAdmin,'ACTIVE','en','Asia/Kolkata',0),
         (@T2,'manager.demo02@safefare.example','+919000000102','Demo Fleet Manager','DEMO_HASH_NOT_FOR_AUTH',@RManager,'ACTIVE','en','Asia/Kolkata',0),
         (@T3,'operator.demo03@safefare.example','+919000000103','Demo Operations User','DEMO_HASH_NOT_FOR_AUTH',@ROperator,'ACTIVE','en','Asia/Kolkata',0);
  DECLARE @U1 bigint;
  SELECT @U1 = id FROM dbo.users WHERE tenant_id=@T1 AND email='admin.demo01@safefare.example';
  DECLARE @U2 bigint;
  SELECT @U2 = id FROM dbo.users WHERE tenant_id=@T2 AND email='manager.demo02@safefare.example';
  DECLARE @U3 bigint;
  SELECT @U3 = id FROM dbo.users WHERE tenant_id=@T3 AND email='operator.demo03@safefare.example';

  /* 5. Menu items */
  INSERT dbo.menu_items(menu_key,title,route_key,route_path,icon,required_permission_code,sort_order,is_visible,is_active)
  VALUES ('demo.dashboard','Dashboard','dashboard','/dashboard','layout-dashboard','device.read',10,1,1),
         ('demo.alarms','Alarms','alarms','/alarms','bell','alarm.read',20,1,1),
         ('demo.reports','Reports','reports','/reports','chart-no-axes-combined','report.read',30,1,1);

  /* 6. Refresh tokens and preferences */
  INSERT dbo.user_refresh_tokens(tenant_id,user_id,token_hash,expires_at,user_agent,ip_address)
  VALUES (@T1,@U1,REPLICATE('a',64),DATEADD(day,30,SYSUTCDATETIME()),'SafeFare demo browser','192.0.2.11'),
         (@T2,@U2,REPLICATE('b',64),DATEADD(day,30,SYSUTCDATETIME()),'SafeFare demo browser','192.0.2.12'),
         (@T3,@U3,REPLICATE('c',64),DATEADD(day,30,SYSUTCDATETIME()),'SafeFare demo browser','192.0.2.13');
  INSERT dbo.user_preferences(tenant_id,user_id,theme,night_mode_enabled,home_modules,device_info_fields,video_layout,track_alarm_type_ids,alarm_popup_close_sec,alarm_popup_max,expiry_reminder_days,expiry_reminder_mode)
  VALUES (@T1,@U1,'lavender',0,N'["dashboard","devices","alarms"]',N'["plate","speed","driver"]','GRID_4',N'[901,902]',30,10,7,'POPUP_AND_BADGE'),
         (@T2,@U2,'sky_blue',1,N'["dashboard","trips","reports"]',N'["plate","speed"]','GRID_4',N'[901]',30,10,3,'BADGE'),
         (@T3,@U3,'dark',0,N'["dashboard","alarms"]',N'["plate","driver"]','GRID_4',N'[902]',30,10,30,'NONE');

  /* 7. Reference data */
  INSERT dbo.device_models(name) VALUES ('Demo Model A'),('Demo Model B'),('Demo Model C');
  DECLARE @M1 int;
  SELECT @M1 = id FROM dbo.device_models WHERE name='Demo Model A';
  DECLARE @M2 int;
  SELECT @M2 = id FROM dbo.device_models WHERE name='Demo Model B';
  DECLARE @M3 int;
  SELECT @M3 = id FROM dbo.device_models WHERE name='Demo Model C';
  INSERT dbo.device_model_protocols(model_id,protocol_code) VALUES (@M1,1),(@M2,2),(@M3,3);
  INSERT dbo.object_types(id,name,category) VALUES (901,'Demo Truck',1),(902,'Demo Bus',1),(903,'Demo Driver',2);
  INSERT dbo.alarm_types(id,code,label,category,default_severity,is_active)
  VALUES (901,'DEMO_DROWSINESS','Drowsiness detected',4,2,1),
         (902,'DEMO_PHONE','Mobile phone use',4,2,1),
         (903,'DEMO_OVERSPEED','Overspeed detected',3,3,1);

  /* 8. Groups, devices, drivers */
  INSERT dbo.device_groups(tenant_id,owner_user_id,name,email,phone)
  VALUES (@T1,@U1,'Demo North Fleet','north@safefare.example','+919100000101'),
         (@T2,@U2,'Demo City Fleet','city@safefare.example','+919100000102'),
         (@T3,@U3,'Demo Bus Fleet','bus@safefare.example','+919100000103');
  DECLARE @G1 bigint;
  SELECT @G1 = id FROM dbo.device_groups WHERE tenant_id=@T1 AND name='Demo North Fleet';
  DECLARE @G2 bigint;
  SELECT @G2 = id FROM dbo.device_groups WHERE tenant_id=@T2 AND name='Demo City Fleet';
  DECLARE @G3 bigint;
  SELECT @G3 = id FROM dbo.device_groups WHERE tenant_id=@T3 AND name='Demo Bus Fleet';
  INSERT dbo.devices(tenant_id,group_id,name,terminal_no,model_id,protocol_code,object_type_id,plate_color,sim_number,camera_count,camera_lines,remark)
  VALUES (@T1,@G1,'Demo Truck AP01','SFDEMO000001',@M1,1,901,'White','919100000201',2,N'[1,2]','Sample truck'),
         (@T2,@G2,'Demo Van AP02','SFDEMO000002',@M2,2,901,'Blue','919100000202',2,N'[1,2]','Sample van'),
         (@T3,@G3,'Demo Bus AP03','SFDEMO000003',@M3,3,902,'Yellow','919100000203',4,N'[1,2,3,4]','Sample bus');
  DECLARE @D1 bigint;
  SELECT @D1 = id FROM dbo.devices WHERE tenant_id=@T1 AND terminal_no='SFDEMO000001';
  DECLARE @D2 bigint;
  SELECT @D2 = id FROM dbo.devices WHERE tenant_id=@T2 AND terminal_no='SFDEMO000002';
  DECLARE @D3 bigint;
  SELECT @D3 = id FROM dbo.devices WHERE tenant_id=@T3 AND terminal_no='SFDEMO000003';
  INSERT dbo.drivers(tenant_id,name,licence_no,ic_card_no,phone,gender,status,remark)
  VALUES (@T1,'Demo Driver One','AP-DEMO-001','CARD-DEMO-001','+919200000101','M','ACTIVE','Sample driver'),
         (@T2,'Demo Driver Two','AP-DEMO-002','CARD-DEMO-002','+919200000102','F','ACTIVE','Sample driver'),
         (@T3,'Demo Driver Three','AP-DEMO-003','CARD-DEMO-003','+919200000103','U','ACTIVE','Sample driver');
  DECLARE @DR1 bigint;
  SELECT @DR1 = id FROM dbo.drivers WHERE tenant_id=@T1 AND licence_no='AP-DEMO-001';
  DECLARE @DR2 bigint;
  SELECT @DR2 = id FROM dbo.drivers WHERE tenant_id=@T2 AND licence_no='AP-DEMO-002';
  DECLARE @DR3 bigint;
  SELECT @DR3 = id FROM dbo.drivers WHERE tenant_id=@T3 AND licence_no='AP-DEMO-003';
  INSERT dbo.device_driver_assignments(tenant_id,device_id,driver_id,assigned_from,source)
  VALUES (@T1,@D1,@DR1,DATEADD(day,-2,SYSUTCDATETIME()),'MANUAL'),
         (@T2,@D2,@DR2,DATEADD(day,-2,SYSUTCDATETIME()),'IC_CARD'),
         (@T3,@D3,@DR3,DATEADD(day,-2,SYSUTCDATETIME()),'VENDOR');

  /* 9. Latest state and position history */
  INSERT dbo.device_latest_state(device_id,tenant_id,device_time,lat,lon,speed_kmh,direction_deg,altitude_m,mileage_km,status_code,acc_on,position_mode,battery_pct,gsm_signal,network_type,sensors,video_capable)
  VALUES (@D1,@T1,DATEADD(minute,-2,SYSUTCDATETIME()),17.6868,83.2185,48.5,90,12,12050.500,1,1,1,95,4,3,N'{"temperature":31,"humidity":55}',1),
         (@D2,@T2,DATEADD(minute,-3,SYSUTCDATETIME()),17.7231,83.3012,22.0,180,10,8020.250,1,1,1,88,3,3,N'{"temperature":30,"humidity":58}',1),
         (@D3,@T3,DATEADD(minute,-4,SYSUTCDATETIME()),17.0000,81.8000,0.0,0,8,22100.000,2,0,1,76,3,3,N'{"temperature":29,"humidity":60}',1);
  INSERT dbo.device_positions(tenant_id,device_id,device_time,lat,lon,speed_kmh,direction_deg,altitude_m,mileage_km,acc_on,run_state,position_state,battery_pct,is_backfill,extra)
  VALUES (@T1,@D1,DATEADD(minute,-3,SYSUTCDATETIME()),17.6800,83.2100,42,85,12,12049.900,1,1,1,95,0,N'{"source":"demo"}'),
         (@T2,@D2,DATEADD(minute,-4,SYSUTCDATETIME()),17.7200,83.3000,18,175,10,8019.900,1,1,1,88,0,N'{"source":"demo"}'),
         (@T3,@D3,DATEADD(minute,-5,SYSUTCDATETIME()),17.0000,81.8000,0,0,8,22099.500,0,2,1,76,0,N'{"source":"demo"}');

  /* 10. Trips and stops */
  INSERT dbo.trips(tenant_id,device_id,driver_id,start_time,end_time,start_lat,start_lon,end_lat,end_lon,distance_km,driving_seconds,idle_seconds,max_speed_kmh,avg_speed_kmh,stop_count,alarm_count)
  VALUES (@T1,@D1,@DR1,DATEADD(hour,-5,SYSUTCDATETIME()),DATEADD(hour,-3,SYSUTCDATETIME()),17.6800,83.2100,17.7500,83.3200,42.500,7200,300,78,38,1,1),
         (@T2,@D2,@DR2,DATEADD(hour,-6,SYSUTCDATETIME()),DATEADD(hour,-4,SYSUTCDATETIME()),17.7200,83.3000,17.8000,83.4000,31.200,6900,500,65,29,1,1),
         (@T3,@D3,@DR3,DATEADD(hour,-7,SYSUTCDATETIME()),DATEADD(hour,-5,SYSUTCDATETIME()),17.0000,81.8000,17.1000,81.9000,28.100,6500,700,58,25,2,1);
  DECLARE @Trip1 bigint;
  SELECT TOP (1) @Trip1 = id FROM dbo.trips WHERE device_id=@D1 ORDER BY start_time DESC;
  DECLARE @Trip2 bigint;
  SELECT TOP (1) @Trip2 = id FROM dbo.trips WHERE device_id=@D2 ORDER BY start_time DESC;
  DECLARE @Trip3 bigint;
  SELECT TOP (1) @Trip3 = id FROM dbo.trips WHERE device_id=@D3 ORDER BY start_time DESC;
  INSERT dbo.trip_stops(trip_id,tenant_id,stop_type,start_time,end_time,lat,lon,address)
  VALUES (@Trip1,@T1,'PARKING',DATEADD(hour,-4,SYSUTCDATETIME()),DATEADD(minute,-235,SYSUTCDATETIME()),17.7000,83.2500,'Demo stop 1'),
         (@Trip2,@T2,'IDLING',DATEADD(hour,-5,SYSUTCDATETIME()),DATEADD(minute,-295,SYSUTCDATETIME()),17.7400,83.3300,'Demo stop 2'),
         (@Trip3,@T3,'PARKING',DATEADD(hour,-6,SYSUTCDATETIME()),DATEADD(minute,-355,SYSUTCDATETIME()),17.0500,81.8500,'Demo stop 3');

  /* 11. Alarm rules and alarms */
  INSERT dbo.alarm_rules(tenant_id,name,handling_mode,process_mode,auto_outcome,popup_enabled,notify_enabled,sound_enabled,group_id,priority,enabled)
  VALUES (@T1,'Demo drowsiness rule','PROCESS','MANUAL',NULL,1,1,1,@G1,10,1),
         (@T2,'Demo phone rule','HIGH_PRIORITY',NULL,NULL,1,1,1,@G2,5,1),
         (@T3,'Demo overspeed rule','DISPLAY_ONLY',NULL,NULL,1,1,0,@G3,50,1);
  DECLARE @AR1 bigint;
  SELECT @AR1 = id FROM dbo.alarm_rules WHERE tenant_id=@T1 AND name='Demo drowsiness rule';
  DECLARE @AR2 bigint;
  SELECT @AR2 = id FROM dbo.alarm_rules WHERE tenant_id=@T2 AND name='Demo phone rule';
  DECLARE @AR3 bigint;
  SELECT @AR3 = id FROM dbo.alarm_rules WHERE tenant_id=@T3 AND name='Demo overspeed rule';
  INSERT dbo.alarm_rule_types(rule_id,alarm_type_id) VALUES (@AR1,901),(@AR2,902),(@AR3,903);

  DECLARE @AlarmTime1 datetime2(3)=DATEADD(minute,-20,SYSUTCDATETIME());
  DECLARE @AlarmTime2 datetime2(3)=DATEADD(minute,-15,SYSUTCDATETIME());
  DECLARE @AlarmTime3 datetime2(3)=DATEADD(minute,-10,SYSUTCDATETIME());
  INSERT dbo.alarms(tenant_id,device_id,driver_id,alarm_type_id,vendor_alarm_id,alarm_time,severity,source,speed_kmh,lat,lon,address,duration_seconds,media_status,handling_status,rule_id,raw_payload)
  VALUES (@T1,@D1,@DR1,901,'DEMO-ALARM-001',@AlarmTime1,2,2,48.5,17.6868,83.2185,'Visakhapatnam demo route',8,'PENDING','NEW',@AR1,N'{"model":"drowsiness","confidence":0.94}'),
         (@T2,@D2,@DR2,902,'DEMO-ALARM-002',@AlarmTime2,2,2,22.0,17.7231,83.3012,'City demo route',12,'PENDING','ACKNOWLEDGED',@AR2,N'{"model":"phone","confidence":0.91}'),
         (@T3,@D3,@DR3,903,'DEMO-ALARM-003',@AlarmTime3,3,1,58.0,17.0000,81.8000,'Bus demo route',20,'NONE','NEW',@AR3,N'{"speed_limit":50}');
  DECLARE @A1 bigint;
  SELECT @A1 = id FROM dbo.alarms WHERE tenant_id=@T1 AND vendor_alarm_id='DEMO-ALARM-001' AND alarm_time=@AlarmTime1;
  DECLARE @A2 bigint;
  SELECT @A2 = id FROM dbo.alarms WHERE tenant_id=@T2 AND vendor_alarm_id='DEMO-ALARM-002' AND alarm_time=@AlarmTime2;
  DECLARE @A3 bigint;
  SELECT @A3 = id FROM dbo.alarms WHERE tenant_id=@T3 AND vendor_alarm_id='DEMO-ALARM-003' AND alarm_time=@AlarmTime3;
  INSERT dbo.alarm_media(tenant_id,alarm_id,alarm_time,media_type,channel,vendor_url,status,attempts,content_type)
  VALUES (@T1,@A1,@AlarmTime1,'IMAGE',1,'https://example.invalid/demo/alarm-001.jpg','PENDING',0,'image/jpeg'),
         (@T2,@A2,@AlarmTime2,'VIDEO',1,'https://example.invalid/demo/alarm-002.mp4','PENDING',0,'video/mp4'),
         (@T3,@A3,@AlarmTime3,'IMAGE',2,'https://example.invalid/demo/alarm-003.jpg','PENDING',0,'image/jpeg');
  INSERT dbo.alarm_actions(tenant_id,alarm_id,alarm_time,action_type,step_no,actor_user_id,assignee_user_id,note,is_automatic)
  VALUES (@T1,@A1,@AlarmTime1,'ACKNOWLEDGE',NULL,@U1,@U1,'Demo alarm acknowledged',0),
         (@T2,@A2,@AlarmTime2,'ASSIGN',NULL,@U2,@U2,'Assigned to fleet manager',0),
         (@T3,@A3,@AlarmTime3,'COMMENT',NULL,@U3,@U3,'Demo event recorded',0);

  /* 12. Commands and targets */
  INSERT dbo.commands(tenant_id,requested_by,command_type,vendor_endpoint,payload,target_count,status)
  VALUES (@T1,@U1,'INSTANT_SHOT','/command/instantShot',N'{"channel":1}',1,'PENDING'),
         (@T2,@U2,'OVERSPEED_SET','/command/travelParamSet',N'{"limit_kmh":80}',1,'SENT'),
         (@T3,@U3,'STATUS_QUERY','/command/propertiesQuery',N'{}',1,'SUCCESS');
  DECLARE @C1 bigint;
  SELECT @C1 = id FROM dbo.commands WHERE tenant_id=@T1 AND command_type='INSTANT_SHOT';
  DECLARE @C2 bigint;
  SELECT @C2 = id FROM dbo.commands WHERE tenant_id=@T2 AND command_type='OVERSPEED_SET';
  DECLARE @C3 bigint;
  SELECT @C3 = id FROM dbo.commands WHERE tenant_id=@T3 AND command_type='STATUS_QUERY';
  INSERT dbo.command_targets(tenant_id,command_id,device_id,terminal_no,vendor_command_no,status,poll_attempts,result)
  VALUES (@T1,@C1,@D1,'SFDEMO000001','DEMO-CMD-001','QUEUED',0,NULL),
         (@T2,@C2,@D2,'SFDEMO000002','DEMO-CMD-002','SENT',1,N'{"accepted":true}'),
         (@T3,@C3,@D3,'SFDEMO000003','DEMO-CMD-003','SUCCESS',1,N'{"online":true}');

  /* 13. Video export jobs */
  INSERT dbo.video_export_jobs(tenant_id,device_id,requested_by,channel,start_time,end_time,data_type,stream_type,vendor_uuid,status,vendor_url)
  VALUES (@T1,@D1,@U1,1,DATEADD(hour,-2,SYSUTCDATETIME()),DATEADD(hour,-1,SYSUTCDATETIME()),0,1,'DEMO-VIDEO-001','REQUESTED','https://example.invalid/video/001'),
         (@T2,@D2,@U2,1,DATEADD(hour,-3,SYSUTCDATETIME()),DATEADD(hour,-2,SYSUTCDATETIME()),2,2,'DEMO-VIDEO-002','READY','https://example.invalid/video/002'),
         (@T3,@D3,@U3,2,DATEADD(hour,-4,SYSUTCDATETIME()),DATEADD(hour,-3,SYSUTCDATETIME()),0,1,'DEMO-VIDEO-003','FAILED',NULL);

  /* 14. Custom voices, geofences, points, rules, bindings, reminders, events */
  INSERT dbo.custom_voices(tenant_id,name,vendor_voice_id,vendor_path,file_size_mb,source)
  VALUES (@T1,'Demo Voice One',9901,'/demo/voice1',1.20,'VENDOR'),
         (@T2,'Demo Voice Two',9902,'/demo/voice2',1.50,'VENDOR'),
         (@T3,'Demo Voice Three',9903,'/demo/voice3',1.80,'UPLOAD');
  DECLARE @V1 bigint;
  SELECT @V1 = id FROM dbo.custom_voices WHERE tenant_id=@T1 AND name='Demo Voice One';
  DECLARE @V2 bigint;
  SELECT @V2 = id FROM dbo.custom_voices WHERE tenant_id=@T2 AND name='Demo Voice Two';
  DECLARE @V3 bigint;
  SELECT @V3 = id FROM dbo.custom_voices WHERE tenant_id=@T3 AND name='Demo Voice Three';
  INSERT dbo.geofences(tenant_id,name,shape_type,color,area_type,enabled,created_by)
  VALUES (@T1,'Demo Depot North','AREA','#1e90ff',1,1,@U1),
         (@T2,'Demo City Boundary','AREA','#ff7f50',8,1,@U2),
         (@T3,'Demo Bus Terminal','POINT','#32a852',3,1,@U3);
  DECLARE @GF1 bigint;
  SELECT @GF1 = id FROM dbo.geofences WHERE tenant_id=@T1 AND name='Demo Depot North';
  DECLARE @GF2 bigint;
  SELECT @GF2 = id FROM dbo.geofences WHERE tenant_id=@T2 AND name='Demo City Boundary';
  DECLARE @GF3 bigint;
  SELECT @GF3 = id FROM dbo.geofences WHERE tenant_id=@T3 AND name='Demo Bus Terminal';
  INSERT dbo.geofence_points(geofence_id,seq,lon,lat) VALUES
  (@GF1,1,83.2100,17.6800),(@GF1,2,83.2200,17.6800),(@GF1,3,83.2200,17.6900),
  (@GF2,1,83.3000,17.7200),(@GF2,2,83.3100,17.7200),(@GF2,3,83.3100,17.7300),
  (@GF3,1,81.8000,17.0000),(@GF3,2,81.8010,17.0010),(@GF3,3,81.8020,17.0020);
  INSERT dbo.geofence_rules(geofence_id,rule_type,no_exit_or_entry,offset_meters,max_speed_kmh,area_speed_kmh,window_from,window_to,completion_pct)
  VALUES (@GF1,3,1,NULL,NULL,NULL,NULL,NULL,NULL),(@GF2,2,NULL,50,NULL,NULL,NULL,NULL,NULL),(@GF3,5,NULL,NULL,NULL,NULL,NULL,NULL,90);
  INSERT dbo.geofence_bindings(geofence_id,target_type,target_id) VALUES (@GF1,'DEVICE',@D1),(@GF2,'DEVICE',@D2),(@GF3,'GROUP',@G3);
  INSERT dbo.geofence_reminders(geofence_id,rule_type,display_usage,tts_text,play_count,voice_id)
  VALUES (@GF1,3,8,'You are entering the depot area',1,NULL),
         (@GF2,2,32,NULL,2,@V2),
         (@GF3,5,8,'Welcome to the bus terminal',1,NULL);
  INSERT dbo.geofence_events(tenant_id,geofence_id,device_id,event_type,event_time,lat,lon,speed_kmh,duration_sec)
  VALUES (@T1,@GF1,@D1,'ENTER',DATEADD(minute,-40,SYSUTCDATETIME()),17.6868,83.2185,20,0),
         (@T2,@GF2,@D2,'OVERSPEED',DATEADD(minute,-30,SYSUTCDATETIME()),17.7231,83.3012,65,45),
         (@T3,@GF3,@D3,'EXIT',DATEADD(minute,-25,SYSUTCDATETIME()),17.0000,81.8000,12,0);

  /* 15. Daily stats and driver scores */
  INSERT dbo.device_daily_stats(tenant_id,device_id,stat_date,distance_km,driving_seconds,idle_seconds,parked_seconds,trip_count,max_speed_kmh,alarm_count,severe_alarm_count)
  VALUES (@T1,@D1,DATEADD(day,-1,CONVERT(date,SYSUTCDATETIME())),120.500,14400,900,30600,3,78,2,1),
         (@T2,@D2,DATEADD(day,-1,CONVERT(date,SYSUTCDATETIME())),98.250,12600,1200,32100,4,65,1,0),
         (@T3,@D3,DATEADD(day,-1,CONVERT(date,SYSUTCDATETIME())),85.750,10800,1500,33600,2,58,1,0);
  INSERT dbo.driver_daily_scores(tenant_id,driver_id,score_date,distance_km,driving_seconds,night_driving_seconds,alarm_count,severe_alarm_count,overspeed_count,score,score_version)
  VALUES (@T1,@DR1,DATEADD(day,-1,CONVERT(date,SYSUTCDATETIME())),120.500,14400,1200,2,1,1,82.50,1),
         (@T2,@DR2,DATEADD(day,-1,CONVERT(date,SYSUTCDATETIME())),98.250,12600,900,1,0,0,94.00,1),
         (@T3,@DR3,DATEADD(day,-1,CONVERT(date,SYSUTCDATETIME())),85.750,10800,600,1,0,0,91.25,1);

  /* 16. Push tokens, notifications, maintenance */
  INSERT dbo.push_tokens(tenant_id,user_id,platform,token,locale,active)
  VALUES (@T1,@U1,'WEB','demo-push-token-001','en',1),(@T2,@U2,'ANDROID','demo-push-token-002','en',1),(@T3,@U3,'IOS','demo-push-token-003','en',1);
  INSERT dbo.notifications(tenant_id,user_id,type,severity,title,body,payload,ref_type,ref_id,channel,delivery)
  VALUES (@T1,@U1,'ALARM',2,'Drowsiness detected','Demo truck driver drowsiness alert',N'{"alarm":"DEMO-ALARM-001"}','ALARM','DEMO-ALARM-001','INAPP','PENDING'),
         (@T2,@U2,'MAINTENANCE',3,'Service due soon','Demo van requires service',N'{"device":"SFDEMO000002"}','DEVICE','SFDEMO000002','PUSH','SENT'),
         (@T3,@U3,'GEOFENCE',3,'Geofence event','Demo bus entered a monitored area',N'{"geofence":"Demo Bus Terminal"}','GEOFENCE','DEMO-GF-003','EMAIL','SKIPPED');
  INSERT dbo.maintenance_reminders(tenant_id,device_id,reminder_type,due_date,due_mileage_km,status)
  VALUES (@T1,@D1,'INSURANCE',DATEADD(day,20,CONVERT(date,SYSUTCDATETIME())),NULL,'OPEN'),
         (@T2,@D2,'SERVICE',DATEADD(day,10,CONVERT(date,SYSUTCDATETIME())),NULL,'NOTIFIED'),
         (@T3,@D3,'MILEAGE',NULL,25000.0,'OPEN');

  /* 17. Report schedules and jobs */
  INSERT dbo.report_schedules(tenant_id,created_by,name,report_type,params,format,cron_expr,recipients,enabled)
  VALUES (@T1,@U1,'Demo Daily Fleet Report','FLEET_SUMMARY',N'{"period":"daily"}','PDF','0 8 * * *',N'["admin.demo01@safefare.example"]',1),
         (@T2,@U2,'Demo Weekly Alarm Report','ALARM_SUMMARY',N'{"period":"weekly"}','XLSX','0 9 * * 1',N'["manager.demo02@safefare.example"]',1),
         (@T3,@U3,'Demo Monthly Driver Report','DRIVER_SCORE',N'{"period":"monthly"}','CSV','0 7 1 * *',N'["operator.demo03@safefare.example"]',1);
  DECLARE @RS1 bigint;
  SELECT @RS1 = id FROM dbo.report_schedules WHERE tenant_id=@T1 AND name='Demo Daily Fleet Report';
  DECLARE @RS2 bigint;
  SELECT @RS2 = id FROM dbo.report_schedules WHERE tenant_id=@T2 AND name='Demo Weekly Alarm Report';
  DECLARE @RS3 bigint;
  SELECT @RS3 = id FROM dbo.report_schedules WHERE tenant_id=@T3 AND name='Demo Monthly Driver Report';
  INSERT dbo.report_jobs(tenant_id,schedule_id,requested_by,report_type,params,format,status)
  VALUES (@T1,@RS1,@U1,'FLEET_SUMMARY',N'{"period":"daily"}','PDF','QUEUED'),
         (@T2,@RS2,@U2,'ALARM_SUMMARY',N'{"period":"weekly"}','XLSX','RUNNING'),
         (@T3,@RS3,@U3,'DRIVER_SCORE',N'{"period":"monthly"}','CSV','DONE');

  /* 18. Ingestion cursors and runs */
  INSERT dbo.ingestion_cursors(tenant_id,vendor_account_id,stream,last_success_at,watermark_time,last_status,consecutive_failures,next_run_at,lease_owner,lease_until)
  VALUES (@T1,@VA1,'ASSETS',DATEADD(minute,-10,SYSUTCDATETIME()),DATEADD(minute,-10,SYSUTCDATETIME()),'OK',0,DATEADD(minute,5,SYSUTCDATETIME()),NULL,NULL),
         (@T2,@VA2,'POSITIONS',DATEADD(minute,-8,SYSUTCDATETIME()),DATEADD(minute,-8,SYSUTCDATETIME()),'IDLE',0,DATEADD(minute,2,SYSUTCDATETIME()),NULL,NULL),
         (@T3,@VA3,'ALARMS',DATEADD(minute,-6,SYSUTCDATETIME()),DATEADD(minute,-6,SYSUTCDATETIME()),'FAILED',2,DATEADD(minute,10,SYSUTCDATETIME()),NULL,NULL);
  INSERT dbo.ingestion_runs(tenant_id,vendor_account_id,stream,started_at,finished_at,status,records_read,records_new,http_status,vendor_code,error)
  VALUES (@T1,@VA1,'ASSETS',DATEADD(minute,-12,SYSUTCDATETIME()),DATEADD(minute,-11,SYSUTCDATETIME()),'OK',25,3,200,200,NULL),
         (@T2,@VA2,'POSITIONS',DATEADD(minute,-9,SYSUTCDATETIME()),DATEADD(minute,-8,SYSUTCDATETIME()),'PARTIAL',120,10,200,206,'Some records were skipped in demo data'),
         (@T3,@VA3,'ALARMS',DATEADD(minute,-7,SYSUTCDATETIME()),DATEADD(minute,-6,SYSUTCDATETIME()),'FAILED',0,0,503,503,'Demo vendor unavailable');

  /* 19. Audit log */
  INSERT dbo.audit_log(tenant_id,actor_user_id,action,entity_type,entity_id,before_data,after_data,ip_address,user_agent,request_id)
  VALUES (@T1,@U1,'DEMO_CREATE','DEVICE','SFDEMO000001',NULL,N'{"name":"Demo Truck AP01"}','192.0.2.11','SafeFare demo','DEMO-REQ-001'),
         (@T2,@U2,'DEMO_ACKNOWLEDGE','ALARM','DEMO-ALARM-002',N'{"handling_status":"NEW"}',N'{"handling_status":"ACKNOWLEDGED"}','192.0.2.12','SafeFare demo','DEMO-REQ-002'),
         (@T3,@U3,'DEMO_REPORT_RUN','REPORT_JOB','3',NULL,N'{"status":"DONE"}','192.0.2.13','SafeFare demo','DEMO-REQ-003');

  PRINT 'SafeFare V2 sample data inserted.';
