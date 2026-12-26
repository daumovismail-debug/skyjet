"""Build and Apple-sign static/Комета.shortcut (and SkyJet.shortcut) v4.0.

100% native Apple Shortcuts actions only (zero guessed third-party intent schemas):
- Dismiss Siri immediately (action #0) so "Привет Siri, Комета" hands mic cleanly to Dictate Text
- Voice-only Dictate Text (never shows a keyboard input box)
- Persistent sessionId ("iphone-kometa") for multi-turn dialog memory & "Ответь ей: ..."
- Autonomous server-side WhatsApp send & read + direct YouTube video playback + personal memory + «Мысли»
- Native iOS Timer (is.workflow.actions.timer.start), Notes (com.apple.mobilenotes.SharingExtension),
  Reminders, Volume, Brightness, Flashlight, Calls, SMS, and clean exit on app/URL launch
"""

from __future__ import annotations

import plistlib
import shutil
import subprocess
import uuid
from pathlib import Path


ENDPOINT_URL = "https://skyjet-voice.onrender.com/api/shortcut"


def _token_string(var_uuid: str, var_name: str, coercion_class: str = ""):
    att = {"OutputName": var_name, "OutputUUID": var_uuid, "Type": "ActionOutput"}
    if coercion_class:
        att["Aggrandizements"] = [
            {"CoercionItemClass": coercion_class, "Type": "WFCoercionVariableAggrandizement"}
        ]
    return {
        "Value": {
            "attachmentsByRange": {"{0, 1}": att},
            "string": "\ufffc",
        },
        "WFSerializationType": "WFTextTokenString",
    }


def _token_attachment(var_uuid: str, var_name: str, coercion_class: str = ""):
    val = {"OutputName": var_name, "OutputUUID": var_uuid, "Type": "ActionOutput"}
    if coercion_class:
        val["Aggrandizements"] = [
            {"CoercionItemClass": coercion_class, "Type": "WFCoercionVariableAggrandizement"}
        ]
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


def _speak_literal(text: str):
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.speaktext",
        "WFWorkflowActionParameters": {
            "WFSpeakTextLanguage": "ru-RU",
            "WFSpeakTextRate": 0.52,
            "WFSpeakTextText": text,
            "WFSpeakTextWait": True,
        },
    }


def _find_contact_by_name(query_uuid: str, query_name: str, out_uuid: str, out_name: str):
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.filter.contacts",
        "WFWorkflowActionParameters": {
            "UUID": out_uuid,
            "CustomOutputName": out_name,
            "WFContentItemLimitEnabled": True,
            "WFContentItemLimitNumber": 1,
            "WFContentItemFilter": {
                "Value": {
                    "WFActionParameterFilterPrefix": 1,
                    "WFActionParameterFilterTemplates": [
                        {
                            "Operator": 99,  # contains
                            "Property": "Name",
                            "Removable": True,
                            "Values": {
                                "String": _token_string(query_uuid, query_name, "WFStringContentItem"),
                            },
                        }
                    ],
                },
                "WFSerializationType": "WFContentPredicateTableTemplate",
            },
        },
    }


def _clean_phone_actions(contact_uuid: str, contact_name: str, tag: str):
    """Extract phone number from Contact, strip non-digits, and convert leading 8XXXXXXXXXX -> 7XXXXXXXXXX."""
    raw_id = str(uuid.uuid4()).upper()
    digits_id = str(uuid.uuid4()).upper()
    norm_id = str(uuid.uuid4()).upper()
    actions = [
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.detect.phonenumber",
            "WFWorkflowActionParameters": {
                "UUID": raw_id,
                "CustomOutputName": f"Телефон {tag}",
                "WFInput": _token_attachment(contact_uuid, contact_name),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.text.replace",
            "WFWorkflowActionParameters": {
                "UUID": digits_id,
                "CustomOutputName": f"Цифры {tag}",
                "WFInput": _token_string(raw_id, f"Телефон {tag}", "WFStringContentItem"),
                "WFReplaceTextFind": "[^0-9]",
                "WFReplaceTextReplace": "",
                "WFReplaceTextRegularExpression": True,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.text.replace",
            "WFWorkflowActionParameters": {
                "UUID": norm_id,
                "CustomOutputName": f"Номер {tag}",
                "WFInput": _token_string(digits_id, f"Цифры {tag}", "WFStringContentItem"),
                "WFReplaceTextFind": "^8([0-9]{10})$",
                "WFReplaceTextReplace": "7$1",
                "WFReplaceTextRegularExpression": True,
            },
        },
    ]
    return actions, norm_id, f"Номер {tag}"


def _two_token_url(prefix: str, var1_uuid: str, var1_name: str, mid: str, var2_uuid: str, var2_name: str):
    full = f"{prefix}\ufffc{mid}\ufffc"
    return {
        "Value": {
            "attachmentsByRange": {
                f"{{{len(prefix)}, 1}}": {
                    "OutputName": var1_name,
                    "OutputUUID": var1_uuid,
                    "Type": "ActionOutput",
                    "Aggrandizements": [
                        {"CoercionItemClass": "WFStringContentItem", "Type": "WFCoercionVariableAggrandizement"}
                    ],
                },
                f"{{{len(prefix) + 1 + len(mid)}, 1}}": {
                    "OutputName": var2_name,
                    "OutputUUID": var2_uuid,
                    "Type": "ActionOutput",
                    "Aggrandizements": [
                        {"CoercionItemClass": "WFStringContentItem", "Type": "WFCoercionVariableAggrandizement"}
                    ],
                },
            },
            "string": full,
        },
        "WFSerializationType": "WFTextTokenString",
    }


def _if_equals(var_uuid: str, var_name: str, expected: str, inner_actions: list):
    gid = str(uuid.uuid4()).upper()
    return [
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": gid,
                "WFCondition": 4,  # is (exact string match)
                "WFConditionalActionString": expected,
                "WFControlFlowMode": 0,
                "WFInput": {
                    "Type": "Variable",
                    "Variable": _token_attachment(var_uuid, var_name, "WFStringContentItem"),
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


def _if_has_value_else(var_uuid: str, var_name: str, then_actions: list, else_actions: list):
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
        *then_actions,
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": gid,
                "WFControlFlowMode": 1,  # Otherwise
            },
        },
        *else_actions,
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
    val_int_id = str(uuid.uuid4()).upper()
    msg_id = str(uuid.uuid4()).upper()
    enc_id = str(uuid.uuid4()).upper()
    query_id = str(uuid.uuid4()).upper()

    wa_contact_id = str(uuid.uuid4()).upper()
    wa_url_id = str(uuid.uuid4()).upper()
    wa_phone_actions, wa_num_id, wa_num_name = _clean_phone_actions(wa_contact_id, "Контакт WhatsApp", "WhatsApp")

    tg_contact_id = str(uuid.uuid4()).upper()
    tg_url_id = str(uuid.uuid4()).upper()
    tg_phone_actions, tg_num_id, tg_num_name = _clean_phone_actions(tg_contact_id, "Контакт Telegram", "Telegram")

    sms_contact_id = str(uuid.uuid4()).upper()
    call_contact_id = str(uuid.uuid4()).upper()

    actions = [
        # 0. Dismiss Siri immediately so "Привет Siri, Комета" NEVER hangs on "Какой текст?" and hands clean mic to Dictate Text!
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.dismisssiri",
            "WFWorkflowActionParameters": {},
        },
        # Continuous autonomous voice loop for background actions (Q&A, volume, brightness, flashlight, reminders, SMS, WhatsApp)
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.repeat.count",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": loop_gid,
                "WFControlFlowMode": 0,
                "WFRepeatCount": 20,
            },
        },
        # 1. Pure Voice Dictation (NEVER pops up a keyboard!)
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
                            },
                            {
                                "WFItemType": 0,
                                "WFKey": {
                                    "Value": {"string": "sessionId"},
                                    "WFSerializationType": "WFTextTokenString",
                                },
                                "WFValue": {
                                    "Value": {"string": "iphone-kometa"},
                                    "WFSerializationType": "WFTextTokenString",
                                },
                            },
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
        _get_dict_key(resp_id, "Ответ SkyJet", "value", val_int_id, "Минуты"),
        _get_dict_key(resp_id, "Ответ SkyJet", "message", msg_id, "Текст"),
        _get_dict_key(resp_id, "Ответ SkyJet", "message_encoded", enc_id, "ТекстURL"),
        _get_dict_key(resp_id, "Ответ SkyJet", "target_query", query_id, "Имя контакта"),
        # 4. Speak SkyJet's reply aloud right over any open app
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.speaktext",
            "WFWorkflowActionParameters": {
                "WFSpeakTextLanguage": "ru-RU",
                "WFSpeakTextRate": 0.52,
                "WFSpeakTextText": _token_string(reply_id, "Ответ", "WFStringContentItem"),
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
        # 6. 100% reliable WhatsApp chat + pre-filled text using real iPhone Contacts (+ 8->7 normalization!)
        *_if_equals(
            action_id,
            "Действие",
            "send_whatsapp",
            [
                _find_contact_by_name(query_id, "Имя контакта", wa_contact_id, "Контакт WhatsApp"),
                *wa_phone_actions,
                *_if_has_value_else(
                    wa_num_id,
                    wa_num_name,
                    [
                        {
                            "WFWorkflowActionIdentifier": "is.workflow.actions.url",
                            "WFWorkflowActionParameters": {
                                "UUID": wa_url_id,
                                "CustomOutputName": "Ссылка WhatsApp",
                                "WFURLActionURL": _two_token_url(
                                    "https://wa.me/",
                                    wa_num_id,
                                    wa_num_name,
                                    "?text=",
                                    enc_id,
                                    "ТекстURL",
                                ),
                            },
                        },
                        {
                            "WFWorkflowActionIdentifier": "is.workflow.actions.openurl",
                            "WFWorkflowActionParameters": {
                                "WFInput": _token_attachment(wa_url_id, "Ссылка WhatsApp", "WFURLContentItem"),
                            },
                        },
                        {"WFWorkflowActionIdentifier": "is.workflow.actions.exit", "WFWorkflowActionParameters": {}},
                    ],
                    [
                        {
                            "WFWorkflowActionIdentifier": "is.workflow.actions.openurl",
                            "WFWorkflowActionParameters": {
                                "WFInput": _token_attachment(url_id, "Ссылка", "WFURLContentItem"),
                            },
                        },
                        {"WFWorkflowActionIdentifier": "is.workflow.actions.exit", "WFWorkflowActionParameters": {}},
                    ],
                ),
            ],
        ),
        # 7. 100% reliable Telegram chat + pre-filled text using real iPhone Contacts (+ 8->7 normalization!)
        *_if_equals(
            action_id,
            "Действие",
            "send_telegram",
            [
                _find_contact_by_name(query_id, "Имя контакта", tg_contact_id, "Контакт Telegram"),
                *tg_phone_actions,
                *_if_has_value_else(
                    tg_num_id,
                    tg_num_name,
                    [
                        {
                            "WFWorkflowActionIdentifier": "is.workflow.actions.url",
                            "WFWorkflowActionParameters": {
                                "UUID": tg_url_id,
                                "CustomOutputName": "Ссылка Telegram",
                                "WFURLActionURL": _two_token_url(
                                    "tg://msg?to=+",
                                    tg_num_id,
                                    tg_num_name,
                                    "&text=",
                                    enc_id,
                                    "ТекстURL",
                                ),
                            },
                        },
                        {
                            "WFWorkflowActionIdentifier": "is.workflow.actions.openurl",
                            "WFWorkflowActionParameters": {
                                "WFInput": _token_attachment(tg_url_id, "Ссылка Telegram", "WFURLContentItem"),
                            },
                        },
                        {"WFWorkflowActionIdentifier": "is.workflow.actions.exit", "WFWorkflowActionParameters": {}},
                    ],
                    [
                        _speak_literal(
                            "Не нашёл номер контакта в телефонной книге. Скажи: запомни, имя и номер."
                        ),
                    ],
                ),
            ],
        ),
        # 8. Native iMessage / SMS silent auto-send (sends 100% automatically without tapping & stays in loop!)
        *_if_equals(
            action_id,
            "Действие",
            "send_sms",
            [
                _find_contact_by_name(query_id, "Имя контакта", sms_contact_id, "Контакт SMS"),
                {
                    "WFWorkflowActionIdentifier": "is.workflow.actions.sendmessage",
                    "WFWorkflowActionParameters": {
                        "ShowWhenRun": False,
                        "WFSendMessageActionRecipients": _token_attachment(sms_contact_id, "Контакт SMS"),
                        "WFSendMessageContent": _token_string(msg_id, "Текст", "WFStringContentItem"),
                    },
                },
                _speak_literal("Отправил. Что дальше?"),
            ],
        ),
        # 9. Native Call
        *_if_equals(
            action_id,
            "Действие",
            "call",
            [
                _find_contact_by_name(query_id, "Имя контакта", call_contact_id, "Контакт звонка"),
                {
                    "WFWorkflowActionIdentifier": "com.apple.mobilephone.call",
                    "WFWorkflowActionParameters": {
                        "WFCallContact": _token_attachment(call_contact_id, "Контакт звонка"),
                    },
                },
                {"WFWorkflowActionIdentifier": "is.workflow.actions.exit", "WFWorkflowActionParameters": {}},
            ],
        ),
        # 10. Native Set Volume (stays in loop)
        *_if_equals(
            action_id,
            "Действие",
            "set_volume",
            [
                {
                    "WFWorkflowActionIdentifier": "is.workflow.actions.setvolume",
                    "WFWorkflowActionParameters": {
                        "WFVolume": _token_attachment(val_id, "Уровень", "WFNumberContentItem"),
                    },
                }
            ],
        ),
        # 11. Native Set Brightness (stays in loop)
        *_if_equals(
            action_id,
            "Действие",
            "set_brightness",
            [
                {
                    "WFWorkflowActionIdentifier": "is.workflow.actions.setbrightness",
                    "WFWorkflowActionParameters": {
                        "WFBrightness": _token_attachment(val_id, "Уровень", "WFNumberContentItem"),
                    },
                }
            ],
        ),
        # 12. Native Flashlight toggle (stays in loop)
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
        # 13. Native Reminder (stays in loop)
        *_if_equals(
            action_id,
            "Действие",
            "reminder",
            [
                {
                    "WFWorkflowActionIdentifier": "is.workflow.actions.addnewreminder",
                    "WFWorkflowActionParameters": {
                        "WFCalendarItemTitle": _token_string(msg_id, "Текст", "WFStringContentItem"),
                    },
                }
            ],
        ),
        # 13b. Native Timer in minutes (stays in loop)
        *_if_equals(
            action_id,
            "Действие",
            "timer",
            [
                {
                    "WFWorkflowActionIdentifier": "is.workflow.actions.timer.start",
                    "WFWorkflowActionParameters": {
                        "WFDuration": {
                            "Value": {
                                "Magnitude": _token_attachment(val_int_id, "Минуты", "WFNumberContentItem"),
                                "Unit": "min",
                            },
                            "WFSerializationType": "WFQuantityFieldValue",
                        },
                    },
                }
            ],
        ),
        # 13c. Native Apple Note (stays in loop)
        *_if_equals(
            action_id,
            "Действие",
            "note",
            [
                {
                    "WFWorkflowActionIdentifier": "com.apple.mobilenotes.SharingExtension",
                    "WFWorkflowActionParameters": {
                        "ShowWhenRun": False,
                        "WFCreateNoteInput": _token_string(msg_id, "Текст", "WFStringContentItem"),
                    },
                }
            ],
        ),
        # 14. Visual Mentor Guide (show annotated screenshot right over the current app!)
        *_if_equals(
            action_id,
            "Действие",
            "show_guide",
            [
                {
                    "WFWorkflowActionIdentifier": "is.workflow.actions.showwebpage",
                    "WFWorkflowActionParameters": {
                        "WFURL": _token_string(url_id, "Ссылка", "WFURLContentItem"),
                        "WFEnterSafariReader": False,
                    },
                },
            ],
        ),
        # 15. Open App / URL — exit cleanly so no popup blocks Google/WhatsApp/Telegram!
        *_if_equals(
            action_id,
            "Действие",
            "open_app",
            [
                {
                    "WFWorkflowActionIdentifier": "is.workflow.actions.openurl",
                    "WFWorkflowActionParameters": {
                        "WFInput": _token_attachment(url_id, "Ссылка", "WFURLContentItem"),
                    },
                },
                {"WFWorkflowActionIdentifier": "is.workflow.actions.exit", "WFWorkflowActionParameters": {}},
            ],
        ),
        *_if_equals(
            action_id,
            "Действие",
            "open_url",
            [
                {
                    "WFWorkflowActionIdentifier": "is.workflow.actions.openurl",
                    "WFWorkflowActionParameters": {
                        "WFInput": _token_attachment(url_id, "Ссылка", "WFURLContentItem"),
                    },
                },
                {"WFWorkflowActionIdentifier": "is.workflow.actions.exit", "WFWorkflowActionParameters": {}},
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


def build_screen_shortcut_plist() -> dict:
    """Build 'Комета Экран' v5.0: instant iPhone screen capture + voice question + visual mentor pointer."""
    shot_id = str(uuid.uuid4()).upper()
    resized_id = str(uuid.uuid4()).upper()
    jpeg_id = str(uuid.uuid4()).upper()
    b64_id = str(uuid.uuid4()).upper()
    dictate_id = str(uuid.uuid4()).upper()
    resp_id = str(uuid.uuid4()).upper()
    reply_id = str(uuid.uuid4()).upper()
    action_id = str(uuid.uuid4()).upper()
    url_id = str(uuid.uuid4()).upper()
    val_int_id = str(uuid.uuid4()).upper()
    msg_id = str(uuid.uuid4()).upper()

    actions = [
        # 0. Dismiss Siri immediately so screenshot captures the real app cleanly
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.dismisssiri",
            "WFWorkflowActionParameters": {},
        },
        # 1. Take Screenshot of ANY currently open iPhone app
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.takescreenshot",
            "WFWorkflowActionParameters": {
                "UUID": shot_id,
                "CustomOutputName": "Скриншот",
            },
        },
        # 2. Resize to 768px width for fast mobile upload
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.image.resize",
            "WFWorkflowActionParameters": {
                "UUID": resized_id,
                "CustomOutputName": "Экран768",
                "WFImage": _token_attachment(shot_id, "Скриншот"),
                "WFImageResizeWidth": 768,
            },
        },
        # 3. Convert to compact JPEG (no metadata)
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.image.convert",
            "WFWorkflowActionParameters": {
                "UUID": jpeg_id,
                "CustomOutputName": "ЭкранJPEG",
                "WFInput": _token_attachment(resized_id, "Экран768"),
                "WFImageFormat": "JPEG",
                "WFImageCompressionQuality": 0.65,
                "WFImagePreserveMetadata": False,
            },
        },
        # 4. Base64 Encode (single line)
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.base64encode",
            "WFWorkflowActionParameters": {
                "UUID": b64_id,
                "CustomOutputName": "ЭкранBase64",
                "WFInput": _token_attachment(jpeg_id, "ЭкранJPEG"),
                "WFEncodeMode": "Encode",
                "WFBase64LineBreakMode": "None",
            },
        },
        # 5. Ask by voice what to do with this screen
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.dictatetext",
            "WFWorkflowActionParameters": {
                "UUID": dictate_id,
                "CustomOutputName": "Вопрос",
                "WFSpeechLanguage": "ru-RU",
                "WFDictateTextStopListening": "After Short Pause",
            },
        },
        # 6. Send voice + screenshot to SkyJet v5.0 Vision Brain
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
                                "WFKey": {"Value": {"string": "text"}, "WFSerializationType": "WFTextTokenString"},
                                "WFValue": _token_string(dictate_id, "Вопрос"),
                            },
                            {
                                "WFItemType": 0,
                                "WFKey": {"Value": {"string": "screenshot"}, "WFSerializationType": "WFTextTokenString"},
                                "WFValue": _token_string(b64_id, "ЭкранBase64", "WFStringContentItem"),
                            },
                            {
                                "WFItemType": 0,
                                "WFKey": {"Value": {"string": "screenshotMime"}, "WFSerializationType": "WFTextTokenString"},
                                "WFValue": {"Value": {"string": "image/jpeg"}, "WFSerializationType": "WFTextTokenString"},
                            },
                            {
                                "WFItemType": 0,
                                "WFKey": {"Value": {"string": "sessionId"}, "WFSerializationType": "WFTextTokenString"},
                                "WFValue": {"Value": {"string": "iphone-kometa"}, "WFSerializationType": "WFTextTokenString"},
                            },
                        ]
                    },
                    "WFSerializationType": "WFDictionaryFieldValue",
                },
            },
        },
        _get_dict_key(resp_id, "Ответ SkyJet", "reply", reply_id, "Ответ"),
        _get_dict_key(resp_id, "Ответ SkyJet", "action", action_id, "Действие"),
        _get_dict_key(resp_id, "Ответ SkyJet", "url", url_id, "Ссылка"),
        _get_dict_key(resp_id, "Ответ SkyJet", "value", val_int_id, "Минуты"),
        _get_dict_key(resp_id, "Ответ SkyJet", "message", msg_id, "Текст"),
        # 7. Speak reply aloud
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.speaktext",
            "WFWorkflowActionParameters": {
                "WFSpeakTextLanguage": "ru-RU",
                "WFSpeakTextRate": 0.52,
                "WFSpeakTextText": _token_string(reply_id, "Ответ", "WFStringContentItem"),
                "WFSpeakTextWait": True,
            },
        },
        # 8. If SkyJet drew a red mentor pointer -> show annotated screen right on top!
        *_if_equals(
            action_id,
            "Действие",
            "show_guide",
            [
                {
                    "WFWorkflowActionIdentifier": "is.workflow.actions.showwebpage",
                    "WFWorkflowActionParameters": {
                        "WFURL": _token_string(url_id, "Ссылка", "WFURLContentItem"),
                        "WFEnterSafariReader": False,
                    },
                }
            ],
        ),
        # 9. Screen-to-action branches (Reminder, Timer, Note, Open URL)
        *_if_equals(
            action_id,
            "Действие",
            "reminder",
            [
                {
                    "WFWorkflowActionIdentifier": "is.workflow.actions.addnewreminder",
                    "WFWorkflowActionParameters": {
                        "WFCalendarItemTitle": _token_string(msg_id, "Текст", "WFStringContentItem"),
                    },
                }
            ],
        ),
        *_if_equals(
            action_id,
            "Действие",
            "timer",
            [
                {
                    "WFWorkflowActionIdentifier": "is.workflow.actions.timer.start",
                    "WFWorkflowActionParameters": {
                        "WFDuration": {
                            "Value": {
                                "Magnitude": _token_attachment(val_int_id, "Минуты", "WFNumberContentItem"),
                                "Unit": "min",
                            },
                            "WFSerializationType": "WFQuantityFieldValue",
                        },
                    },
                }
            ],
        ),
        *_if_equals(
            action_id,
            "Действие",
            "note",
            [
                {
                    "WFWorkflowActionIdentifier": "com.apple.mobilenotes.SharingExtension",
                    "WFWorkflowActionParameters": {
                        "ShowWhenRun": False,
                        "WFCreateNoteInput": _token_string(msg_id, "Текст", "WFStringContentItem"),
                    },
                }
            ],
        ),
        *_if_equals(
            action_id,
            "Действие",
            "open_url",
            [
                {
                    "WFWorkflowActionIdentifier": "is.workflow.actions.openurl",
                    "WFWorkflowActionParameters": {
                        "WFInput": _token_attachment(url_id, "Ссылка", "WFURLContentItem"),
                    },
                }
            ],
        ),
    ]

    return {
        "WFWorkflowActions": actions,
        "WFWorkflowClientVersion": "2605.0.5",
        "WFWorkflowHasOutputFallback": False,
        "WFWorkflowHasShortcutInputVariables": False,
        "WFWorkflowIcon": {
            "WFWorkflowIconGlyphNumber": 59740,
            "WFWorkflowIconStartColor": 4282601983,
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
    unsigned = base / "data" / "Комета.unsigned.shortcut"
    signed_cometa = base / "static" / "Комета.shortcut"
    signed_skyjet = base / "static" / "SkyJet.shortcut"
    unsigned.parent.mkdir(parents=True, exist_ok=True)
    with unsigned.open("wb") as fh:
        plistlib.dump(build_shortcut_plist(), fh, fmt=plistlib.FMT_BINARY)

    subprocess.run(
        ["shortcuts", "sign", "--mode", "anyone", "--input", str(unsigned), "--output", str(signed_cometa)],
        check=True,
    )
    shutil.copy2(signed_cometa, signed_skyjet)
    unsigned.unlink(missing_ok=True)
    print(f"SIGNED OK: {signed_cometa} ({signed_cometa.stat().st_size} bytes)")

    unsigned_scr = base / "data" / "Комета Экран.unsigned.shortcut"
    signed_scr = base / "static" / "Комета Экран.shortcut"
    signed_scr_ascii = base / "static" / "Kometa-Screen.shortcut"
    with unsigned_scr.open("wb") as fh:
        plistlib.dump(build_screen_shortcut_plist(), fh, fmt=plistlib.FMT_BINARY)
    subprocess.run(
        ["shortcuts", "sign", "--mode", "anyone", "--input", str(unsigned_scr), "--output", str(signed_scr)],
        check=True,
    )
    shutil.copy2(signed_scr, signed_scr_ascii)
    unsigned_scr.unlink(missing_ok=True)
    print(f"SIGNED OK: {signed_scr} ({signed_scr.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
