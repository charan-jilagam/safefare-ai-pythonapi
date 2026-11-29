"""One typed method per BSJ / GPSTrackTech endpoint (BSJ_API_EN_latest-20250616.pdf), plus the /path/* geofence
endpoints the production service also uses. Every method takes the tenant id first and returns a VendorResult.

Safety note: several vendor GET endpoints are DESTRUCTIVE (1.3 delVehicle, 2.3 group/remove, 6.3 delUser, 8.x commands);
callers must never retry them blindly."""
from __future__ import annotations

from typing import Any, Iterable, Mapping

from .client import VendorClient, get_client
from .status import VendorResult

JSON = Mapping[str, Any]


def _csv(v: Iterable[Any] | str | int) -> str:
    if isinstance(v, (str, int)):
        return str(v)
    return ",".join(str(x) for x in v)


class BsjApi:
    """Thin facade; `client` is injectable for tests."""

    def __init__(self, client: VendorClient | None = None):
        self._c = client

    @property
    def c(self) -> VendorClient:
        return self._c or get_client()

    # ---- 1. devices -------------------------------------------------------------------------------------
    def add_vehicle(self, t: int, body: JSON) -> VendorResult:                        # 1.1
        return self.c.post(t, "/vehicle/addVehicle", body)

    def update_vehicle(self, t: int, body: JSON) -> VendorResult:                     # 1.2
        return self.c.post(t, "/vehicle/updateVehicle", body)

    def delete_vehicles(self, t: int, vehicle_ids: Iterable[int] | int) -> VendorResult:   # 1.3 (destructive GET)
        return self.c.get(t, "/vehicle/delVehicle", {"vehicleIds": _csv(vehicle_ids)})

    def get_vehicle(self, t: int, vehicle_id: int) -> VendorResult:                   # 1.4
        return self.c.get(t, "/vehicle/getVehicle", {"vehicleId": vehicle_id})

    def get_vehicle_list(self, t: int, group_id: int) -> VendorResult:                # 1.5
        return self.c.get(t, "/vehicle/getVehicleList", {"groupId": group_id})

    def get_terminal_types(self, t: int) -> VendorResult:                             # 1.6
        return self.c.get(t, "/vehicle/getTerminalType")

    def get_device_types(self, t: int, type_: int) -> VendorResult:                   # 1.7
        return self.c.get(t, "/vehicle/getDeviceType", {"type": type_})

    def get_child_vehicles(self, t: int, user_id: int | None = None) -> VendorResult:  # 1.8
        return self.c.get(t, "/vehicle/getChildVehicle", {"userId": user_id})

    def transfer_vehicle(self, t: int, body: JSON) -> VendorResult:                   # 1.9 {groupId, oldUserId, newUserId, ...}
        return self.c.post(t, "/vehicle/transferVehicle", body)

    # ---- 2. groups --------------------------------------------------------------------------------------
    def add_group(self, t: int, body: JSON) -> VendorResult:                          # 2.1 {groupName, email, phone, userId}
        return self.c.post(t, "/group/add", body)

    def modify_group(self, t: int, body: JSON) -> VendorResult:                       # 2.2
        return self.c.post(t, "/group/modify", body)

    def remove_groups(self, t: int, ids: Iterable[int] | int) -> VendorResult:        # 2.3 (destructive GET)
        return self.c.get(t, "/group/remove", {"ids": _csv(ids)})

    def get_group(self, t: int, group_id: int) -> VendorResult:                       # 2.4
        return self.c.get(t, "/group/one", {"groupId": group_id})

    def list_groups(self, t: int) -> VendorResult:                                    # 2.5
        return self.c.get(t, "/group/list")

    def get_user_devices(self, t: int, user_id: int | None = None) -> VendorResult:   # 2.6 organisation + devices tree
        return self.c.get(t, "/monitor/getUserDevice", {"userId": user_id})

    # ---- 3. monitor / track -----------------------------------------------------------------------------
    def realtime(self, t: int, query_type: str, params: list[str]) -> VendorResult:   # 3.1 0 = by name, 1 = by device id
        return self.c.post(t, "/monitor/getRealTimeInfo", {"queryType": str(query_type), "queryParams": params})

    def track(self, t: int, begin: str, end: str, query_type: int, query_param: str, filter_time: int = 0,
              stop_status: int = 0, pos_status: int = 0) -> VendorResult:             # 3.2 times: yyyy-MM-dd HH:mm:ss
        return self.c.get(t, "/track/getTrackList", {
            "filterTime": filter_time, "stopStatus": stop_status, "posStatus": pos_status,
            "beginTime": begin, "endTime": end, "queryType": query_type, "queryParam": query_param})

    # ---- 4. video ---------------------------------------------------------------------------------------
    def record_query(self, t: int, body: JSON) -> VendorResult:                       # 4.1
        return self.c.post(t, "/video/devRecordQuery", body)

    def ftp_upload(self, t: int, body: JSON) -> VendorResult:                         # 4.4
        return self.c.post(t, "/video/devFtpUpload", body)

    def upload_result(self, t: int, uuid: str) -> VendorResult:                       # 4.5
        return self.c.get(t, "/cmd/getUploadResult", {"uuid": uuid})

    def monthly_calendar(self, t: int, terminal_no: str, year_month: str) -> VendorResult:  # 4.6
        return self.c.get(t, "/video/monthlyCalendar", {"terminalNo": terminal_no, "yearMonth": year_month})

    def av_sdk_token(self, t: int) -> VendorResult:                                   # 4.2/4.3 web video SDK token
        return self.c.get(t, "/video/getAvSdkTempTk")

    # ---- 5. alarms & reports ----------------------------------------------------------------------------
    def adas_alarms(self, t: int, body: JSON) -> VendorResult:                        # 5.1 {ids, pageNumber, pageSize, queryType, startTime, endTime}
        return self.c.post(t, "/alarm/recentlyAdasList", body)

    def parking_report(self, t: int, body: JSON) -> VendorResult:                     # 5.2
        return self.c.post(t, "/parkingReport/list", body)

    def multimedia(self, t: int, body: JSON) -> VendorResult:                         # 5.3
        return self.c.post(t, "/multi/list", body)

    def recent_alarms(self, t: int, body: JSON) -> VendorResult:                      # 5.4
        return self.c.post(t, "/alarm/recentlyList", body)

    def driving_report(self, t: int, body: JSON) -> VendorResult:                     # 5.5
        return self.c.post(t, "/drivingReport/list", body)

    def mileage_report(self, t: int, body: JSON) -> VendorResult:                     # 5.6
        return self.c.post(t, "/mileageReport/list", body)

    def alarm_types(self, t: int, type_: int = 0) -> VendorResult:                    # 5.7
        return self.c.get(t, "/alarm/getAlarmType", {"type": type_})

    def alarm_info(self, t: int, body: JSON) -> VendorResult:                         # 5.8
        return self.c.post(t, "/alarm/getAlarmInfo", body)

    # ---- 6. vendor users --------------------------------------------------------------------------------
    def add_user(self, t: int, body: JSON) -> VendorResult:                           # 6.1
        return self.c.post(t, "/user/addUser", body)

    def update_user(self, t: int, body: JSON) -> VendorResult:                        # 6.2
        return self.c.post(t, "/user/updateUser", body)

    def delete_user(self, t: int, user_id: int) -> VendorResult:                      # 6.3 (destructive GET)
        return self.c.get(t, "/user/delUser", {"userId": user_id})

    def user_tree(self, t: int) -> VendorResult:                                      # 6.4
        return self.c.get(t, "/user/getUserTree")

    def get_user(self, t: int, user_id: int | None = None) -> VendorResult:           # 6.5
        return self.c.get(t, "/user/getOne", {"userId": user_id})

    def current_user(self, t: int) -> VendorResult:                                   # 6.6
        return self.c.get(t, "/user/getCurrentUser")

    # ---- 7. authorisation -------------------------------------------------------------------------------
    def recharge(self, t: int, body: JSON) -> VendorResult:                           # 7.1 may deduct coins
        return self.c.post(t, "/vehicle/vehicleRecharge", body)

    # ---- 8. commands ------------------------------------------------------------------------------------
    def properties_query(self, t: int, vehicle_id: int) -> VendorResult:              # 8.1
        return self.c.get(t, "/command/propertiesQuery", {"vehicleId": vehicle_id})

    def command_result(self, t: int, command_no: str) -> VendorResult:                # 8.2
        return self.c.get(t, "/command/getResult", {"commandNo": command_no})

    def waken_device(self, t: int, terminal_no: str) -> VendorResult:                 # 8.3
        return self.c.get(t, "/command/wakenDevice", {"terminalNo": terminal_no})

    def batch_command_result(self, t: int, command_nos: list[str]) -> VendorResult:   # 8.4
        return self.c.post(t, "/command/getBatchResult", command_nos)

    def pass_through(self, t: int, query: JSON) -> VendorResult:
        return self.c.get(t, "/command/queryPassThroughData", query)

    # GET-style commands take (terminalNo, text); POST-style commands take a JSON body.
    COMMANDS_GET = {
        "text_download": "/command/textDownload",           # 8.5
        "odometer_read_set": "/command/vehicleOdometerReadSet",  # 8.8
        "oil_electric_set": "/command/oilElectricSet",      # 8.9 (oilSetType)
        "travel_param_set": "/command/travelParamSet",      # 8.10 overspeed
        "back_param_set": "/command/backParamSet",          # 8.11
        "instant_shot": "/command/instantShot",             # 8.12
        "bsd_param_set": "/command/bsdParamSet",            # 8.15
        "timezone_set": "/command/timezoneSet",             # 8.16
        "work_mode_set": "/command/workModeCodeSet",        # 8.17 (workType)
        "phone_monitor": "/command/phoneMonitor",           # 8.24
    }
    COMMANDS_POST = {
        "adas_param_set": "/command/adasParamSet",          # 8.6
        "dms_param_set": "/command/dmsParamSet",            # 8.7
        "timing_photo_set": "/command/timingPhotoSet",      # 8.13
        "custom_voice_download": "/command/customVoiceDownLoad",  # 8.14
        "output_control_set": "/command/outputControlSet",  # 8.18
        "bluetooth_set": "/command/bluetoothSet",           # 8.19
        "fuel_set": "/command/fuelSet",                     # 8.20
        "temperature_set": "/command/temperatureSet",       # 8.21
        "load_set": "/command/loadSet",                     # 8.22
        "ain_set": "/command/ainSet",                       # 8.23
    }

    def command(self, t: int, name: str, payload: JSON) -> VendorResult:
        if name in self.COMMANDS_GET:
            return self.c.get(t, self.COMMANDS_GET[name], payload)
        if name in self.COMMANDS_POST:
            return self.c.post(t, self.COMMANDS_POST[name], payload)
        raise KeyError(f"unknown vendor command {name!r}")

    # ---- 9. custom audio --------------------------------------------------------------------------------
    def add_voice(self, t: int, user_id: int, name: str, filename: str, content: bytes) -> VendorResult:  # 9.1 (WAV)
        return self.c.post_form(t, "/voice/addVoice", {"userId": str(user_id), "name": name},
                                {"file": (filename, content, "audio/wav")})

    def get_voices(self, t: int, user_id: int) -> VendorResult:                       # 9.2
        return self.c.get(t, "/voice/getVoice", {"userId": user_id})

    # ---- geofence paths (not in the 2025-06 PDF; used by the production service) ------------------------
    def path_list(self, t: int, query: JSON) -> VendorResult:
        return self.c.get(t, "/path/list", query)

    def path_one(self, t: int, path_id: int) -> VendorResult:
        return self.c.get(t, "/path/one", {"id": path_id})

    def path_add(self, t: int, body: JSON) -> VendorResult:
        return self.c.post(t, "/path/add", body)

    def path_modify(self, t: int, body: JSON) -> VendorResult:
        return self.c.post(t, "/path/modify", body)

    def path_remove(self, t: int, ids: Iterable[int] | int) -> VendorResult:          # destructive GET
        return self.c.get(t, "/path/remove", {"ids": _csv(ids)})

    def path_voices(self, t: int) -> VendorResult:
        return self.c.get(t, "/path/getVoice")


bsj = BsjApi()
