"""Build and Apple-sign static/SkyJet.shortcut for 1-tap iPhone installation."""

from __future__ import annotations

import plistlib
import subprocess
import uuid
from pathlib import Path


ENDPOINT_URL = "https://skyjet-voice.onrender.com/api/shortcut"


def _token_string(var_uuid: str, var_name: str, aggrandizements=None):
    att = {"OutputName": var_name, "OutputUUID": var_uuid, "Type": "ActionOutput"}
    if aggrandizements:
        att["Aggrandizements"] = aggrandizements
    return {
        "Value": {
            "attachmentsByRange": {"{0, 1}": att},
            "string": "\ufffc",
        },
        "WFSerializationType": "WFTextTokenString",
    }


def _token_attachment(var_uuid: str, var_name: str, aggrandizements=None):
    val = {"OutputName": var_name, "OutputUUID": var_uuid, "Type": "ActionOutput"}
    if aggrandizements:
        val["Aggrandizements"] = aggrandizements
    return {
        "Value": val,
        "WFSerializationType": "WFTextTokenAttachment",
    }


def _get_dict_key(dict_uuid: str, dict_name: str, key: str, out_uuid: str, out_name: str):
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.getvalueforkey",
        "WFWorkflowActionParameters": {
            "UUID": out_uuid,
            "CustomOutputName": out_name,
            "WFDictionaryKey": key,
            "WFInput": _token_attachment(dict_uuid, dict_name),
        },
    }


def _if_equals(var_uuid: str, var_name: str, expected: str, inner_actions: list):
    gid = str(uuid.uuid4()).upper()
    return [
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": gid,
                "WFCondition": 4,  # equals
                "WFConditionalActionString": expected,
                "WFControlFlowMode": 0,
                "WFInput": {
                    "Type": "Variable",
                    "Variable": _token_attachment(var_uuid, var_name),
                },
            },
        },
        *inner_actions,
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": gid,
                "WFControlFlowMode": 2,
            },
        },
    ]


def _if_has_value(var_uuid: str, var_name: str, inner_actions: list):
    gid = str(uuid.uuid4()).upper()
    return [
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": gid,
                "WFCondition": 100,  # has any value
                "WFControlFlowMode": 0,
                "WFInput": {
                    "Type": "Variable",
                    "Variable": _token_attachment(var_uuid, var_name),
                },
            },
        },
        *inner_actions,
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": gid,
                "WFControlFlowMode": 2,
            },
        },
    ]


def build_shortcut_plist() -> dict:
    loop_gid = str(uuid.uuid4()).upper()
    dictate_id = str(uuid.uuid4()).upper()
    resp_id = str(uuid.uuid4()).upper()
    reply_id = str(uuid.uuid4()).upper()
    action_id = str(uuid.uuid4()).upper()
    url_id = str(uuid.uuid4()).upper()
    val_id = str(uuid.uuid4()).upper()
    msg_id = str(uuid.uuid4()).upper()

    actions = [
        # Repeat 20 times (continuous hands-free voice loop over any app until you say "Стоп")
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.repeat.count",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": loop_gid,
                "WFControlFlowMode": 0,
                "WFRepeatCount": 20,
            },
        },
        # 1. Native Apple Dictation (Russian, stops right after a short pause)
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.dictatetext",
            "WFWorkflowActionParameters": {
                "UUID": dictate_id,
                "CustomOutputName": "Голос",
                "WFSpeechLanguage": "ru-RU",
                "WFDictateTextStopListening": "After Short Pause",
            },
        },
        # 2. Send spoken text to SkyJet Cloud Brain (/api/shortcut)
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
            "WFWorkflowActionParameters": {
                "UUID": resp_id,
                "CustomOutputName": "Ответ SkyJet",
                "WFURL": ENDPOINT_URL,
                "WFHTTPMethod": "POST",
                "WFHTTPBodyType": "JSON",
                "WFJSONValues": {
                    "Value": {
                        "WFDictionaryFieldValueItems": [
                            {
                                "WFItemType": 0,
                                "WFKey": {
                                    "Value": {"string": "text"},
                                    "WFSerializationType": "WFTextTokenString",
                                },
                                "WFValue": _token_string(dictate_id, "Голос"),
                            }
                        ]
                    },
                    "WFSerializationType": "WFDictionaryFieldValue",
                },
            },
        },
        # 3. Extract flat fields
        _get_dict_key(resp_id, "Ответ SkyJet", "reply", reply_id, "Ответ"),
        _get_dict_key(resp_id, "Ответ SkyJet", "action", action_id, "Действие"),
        _get_dict_key(resp_id, "Ответ SkyJet", "url", url_id, "Ссылка"),
        _get_dict_key(resp_id, "Ответ SkyJet", "value_float", val_id, "Уровень"),
        _get_dict_key(resp_id, "Ответ SkyJet", "message", msg_id, "Текст"),
        # 4. Speak SkyJet's reply aloud right over any open app
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.speaktext",
            "WFWorkflowActionParameters": {
                "WFSpeakTextLanguage": "ru-RU",
                "WFSpeakTextRate": 0.52,
                "WFSpeakTextText": _token_string(reply_id, "Ответ"),
                "WFSpeakTextWait": True,
            },
        },
        # 5. Stop loop if user said "Стоп"
        *_if_equals(
            action_id,
            "Действие",
            "stop",
            [{"WFWorkflowActionIdentifier": "is.workflow.actions.exit", "WFWorkflowActionParameters": {}}],
        ),
        # 6. Native Set Volume
        *_if_equals(
            action_id,
            "Действие",
            "set_volume",
            [
                {
                    "WFWorkflowActionIdentifier": "is.workflow.actions.setvolume",
                    "WFWorkflowActionParameters": {
                        "WFVolume": _token_attachment(val_id, "Уровень"),
                    },
                }
            ],
        ),
        # 7. Native Set Brightness
        *_if_equals(
            action_id,
            "Действие",
            "set_brightness",
            [
                {
                    "WFWorkflowActionIdentifier": "is.workflow.actions.setbrightness",
                    "WFWorkflowActionParameters": {
                        "WFBrightness": _token_attachment(val_id, "Уровень"),
                    },
                }
            ],
        ),
        # 8. Native Flashlight toggle
        *_if_equals(
            action_id,
            "Действие",
            "flashlight",
            [
                {
                    "WFWorkflowActionIdentifier": "is.workflow.actions.flashlight",
                    "WFWorkflowActionParameters": {"operation": "Toggle"},
                }
            ],
        ),
        # 9. Native Reminder
        *_if_equals(
            action_id,
            "Действие",
            "reminder",
            [
                {
                    "WFWorkflowActionIdentifier": "is.workflow.actions.addnewreminder",
                    "WFWorkflowActionParameters": {
                        "WFCalendarItemTitle": _token_string(msg_id, "Текст"),
                    },
                }
            ],
        ),
        # 10. Open URL / App / WhatsApp / Telegram if returned
        *_if_has_value(
            url_id,
            "Ссылка",
            [
                {
                    "WFWorkflowActionIdentifier": "is.workflow.actions.openurl",
                    "WFWorkflowActionParameters": {
                        "WFInput": _token_attachment(url_id, "Ссылка"),
                    },
                }
            ],
        ),
        # End Repeat
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.repeat.count",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": loop_gid,
                "WFControlFlowMode": 2,
            },
        },
    ]

    return {
        "WFWorkflowActions": actions,
        "WFWorkflowClientVersion": "2605.0.5",
        "WFWorkflowHasOutputFallback": False,
        "WFWorkflowHasShortcutInputVariables": False,
        "WFWorkflowIcon": {
            "WFWorkflowIconGlyphNumber": 59771,
            "WFWorkflowIconStartColor": 431817727,
        },
        "WFWorkflowImportQuestions": [],
        "WFWorkflowInputContentItemClasses": ["WFStringContentItem"],
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowOutputContentItemClasses": [],
        "WFWorkflowTypes": ["NCWidget", "Watch"],
    }


def main() -> None:
    base = Path(__file__).resolve().parent
    unsigned = base / "data" / "SkyJet.unsigned.shortcut"
    signed = base / "static" / "SkyJet.shortcut"
    unsigned.parent.mkdir(parents=True, exist_ok=True)
    with unsigned.open("wb") as fh:
        plistlib.dump(build_shortcut_plist(), fh, fmt=plistlib.FMT_BINARY)

    subprocess.run(
        ["shortcuts", "sign", "--mode", "anyone", "--input", str(unsigned), "--output", str(signed)],
        check=True,
    )
    unsigned.unlink(missing_ok=True)
    print(f"SIGNED OK: {signed} ({signed.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
