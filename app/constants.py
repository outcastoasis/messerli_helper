"""Shared application constants."""

from app.metadata import (
    APP_ALWAYS_SHOW_TUTORIAL_ON_START,
    APP_DATA_DIR_NAME,
    APP_EXECUTABLE_NAME,
    APP_NAME,
    APP_UPDATE_CHANNEL_LABEL,
)

BLOCK_TYPE_WORK = "work"
BLOCK_TYPE_BREAK = "break"
BLOCK_TYPE_COMPENSATION = "compensation"

GENERAL_WORK_REMARK = "10: Allgemein"

WORK_REMARKS = [
    "Admin",
    "Projektleitung",
    "Meeting",
    "Ing. Detailplanung",
    "Ing. Programmierung",
    "Ing. IBN",
    "Sys. AVOR",
    "Sys. Installation",
    "Sys. Rückbau",
    "Fahrt",
    "Event Aufbau",
    "Event Abbau",
    "Event Betreuung",
    GENERAL_WORK_REMARK,
]

BREAK_REMARKS = [
    "Mittag",
    "Pause",
]

COMPENSATION_REMARK = "Kompensation"
COMPENSATION_REMARKS = [COMPENSATION_REMARK]

REMARK_COLORS = {
    "Admin": "#A3B2C6",
    "Projektleitung": "#6F89AD",
    "Meeting": "#486583",
    "Ing. Detailplanung": "#5B8DEF",
    "Ing. Programmierung": "#4676C5",
    "Ing. IBN": "#315B9B",
    "Fahrt": "#2FAF98",
    "Sys. AVOR": "#8CB2E3",
    "Sys. Installation": "#5C8FD5",
    "Sys. Rückbau": "#2F63AC",
    "Event Aufbau": "#E38DAA",
    "Event Abbau": "#D76088",
    "Event Betreuung": "#B93D68",
    GENERAL_WORK_REMARK: "#7C3AED",
    "Mittag": "#D62839",
    "Pause": "#9C6644",
    "Kompensation": "#2A9D8F",
}

PROJECT_BADGE_COLORS = [
    "#BFDBFE",
    "#BBF7D0",
    "#FDE68A",
    "#FBCFE8",
    "#C4B5FD",
    "#A5F3FC",
    "#FDBA74",
    "#FECACA",
]

WORK_COST_TYPES = {
    "Admin": "30.01",
    "Projektleitung": "30.02",
    "Meeting": "30.03",
    "Fahrt": "30.04",
    "Ing. Detailplanung": "30.05",
    "Ing. Programmierung": "30.06",
    "Ing. IBN": "30.07",
    "Sys. AVOR": "30.08",
    "Sys. Installation": "30.09",
    "Sys. Rückbau": "30.10",
    "Event Aufbau": "30.11",
    "Event Abbau": "30.12",
    "Event Betreuung": "30.13",
    GENERAL_WORK_REMARK: "10",
}

WORK_COST_TYPE_LABELS = {code: label for label, code in WORK_COST_TYPES.items()}
BREAK_COST_TYPE_CODE = "P"
COMPENSATION_COST_TYPE_CODE = "K-ÜS"

DEFAULT_WEB_BASE_URL = "https://webapp.rebsamen.net"
DEFAULT_CERTIFICATE_FINGERPRINT = (
    "286B0EA19A2CF22237A9E58AD96E9D27F136C49FFF1E4863509586FD63B18395"
)
CERTIFICATE_MODE_AUTOMATIC = "automatic"
CERTIFICATE_MODE_STRICT = "strict"
CERTIFICATE_MODE_PINNED = "pinned_certificate"
TRANSFER_MODE_KEYBOARD = "keyboard"
TRANSFER_MODE_WEBAPI = "webapi"

SLOT_MINUTES = 15
TIMELINE_START_HOUR = 0
TIMELINE_END_HOUR = 24
TIMELINE_PRIMARY_START_HOUR = 6
TIMELINE_PRIMARY_END_HOUR = 18
TIMELINE_DEFAULT_VISIBLE_HOUR = 6
MAX_FAVORITE_PROJECTS = 6

DEFAULT_COUNTDOWN_SECONDS = 3
DEFAULT_TYPING_INTERVAL = 0.12
BACKGROUND_SYNC_INTERVAL_SECONDS = 5 * 60
BACKGROUND_SYNC_START_DELAY_SECONDS = 10
TARGET_PRODUCTIVE_MINUTES_BY_WEEKDAY = {
    0: 8 * 60 + 30,
    1: 8 * 60 + 30,
    2: 8 * 60 + 30,
    3: 8 * 60 + 30,
    4: 8 * 60,
    5: 0,
    6: 0,
}

MESSERLI_MINUTE_SUFFIX = {
    0: "00",
    15: "25",
    30: "50",
    45: "75",
}
