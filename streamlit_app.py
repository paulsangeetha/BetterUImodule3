from __future__ import annotations

import hmac
import json
import os
import uuid
from pathlib import Path
from typing import Any

import streamlit as st

from components.surveillance_ui import render_database_intro
from components.surveillance_ui import render_district_shell
from components.surveillance_ui import render_metric_cards
from components.surveillance_ui import render_module3_hero
from components.surveillance_ui import render_section_kicker
from notification import DHO_ACTIONS
from notification import DISEASE_TEXT
from notification import generate_citizen_advisory
from notification import generate_dho_mobile_message
from sarvam_gateway import SARVAM_MODEL_SELECTION
from sarvam_gateway import SarvamConfig
from sarvam_gateway import SarvamGateway
from storage import SurveillanceStore
from styles.theme import inject_theme
from surveillance import DiseaseSurveillanceEngine


SAMPLE_DATA_PATH = Path("sample_weekly_data.json")

LANGUAGE_LABELS = {
    "english": "English",
    "tamil": "Tamil",
    "kannada": "Kannada",
    "auto": "Auto by state",
}


def load_sample_data() -> list[dict[str, Any]]:
    return json.loads(SAMPLE_DATA_PATH.read_text(encoding="utf-8"))


def parse_uploaded_json(uploaded_file: Any) -> list[dict[str, Any]] | dict[str, Any]:
    return json.loads(uploaded_file.getvalue().decode("utf-8"))


def normalize_payload(payload: list[dict[str, Any]] | dict[str, Any]) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return payload
    if "weekly_health_data" in payload:
        data = payload["weekly_health_data"]
        return data if isinstance(data, list) else [data]
    return [payload]


def risk_tone(score: int) -> str:
    if score >= 9:
        return "Critical"
    if score == 8:
        return "Warning"
    if score >= 6:
        return "Watch"
    if score > 4:
        return "Monitor"
    return "Normal"


def max_metric(metrics: dict[str, Any], suffix: str = "") -> str:
    numeric = {
        key: value
        for key, value in metrics.items()
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    }
    if not numeric:
        return "-"
    key, value = max(numeric.items(), key=lambda item: item[1])
    return f"{key}: {value:.2f}{suffix}"


def signal_rows(signal_points: dict[str, Any]) -> list[dict[str, Any]]:
    labels = {
        "baseline_deviation": "Baseline deviation",
        "z_score": "Z-score",
        "ewma_trend": "EWMA trend",
        "opd_rate": "OPD-normalized rate",
        "lab_confirmation": "Lab confirmation",
        "field_notes": "ASHA field notes",
    }
    return [
        {"Signal": labels.get(key, key), "Points": value}
        for key, value in signal_points.items()
        if value
    ]


def result_rows(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for item in results:
        anomaly = item.get("anomaly") or {}
        alert = item.get("alert") or {}
        classification_details = item.get("classification_details") or {}
        triggered = anomaly.get("triggered_symptoms") or []
        rows.append(
            {
                "District": item.get("district"),
                "Status": item.get("status"),
                "Risk Score": anomaly.get("risk_score", 0),
                "Tone": risk_tone(int(anomaly.get("risk_score", 0) or 0)),
                "Likely Disease": item.get("classification") or "-",
                "Classification Method": classification_details.get("method", "-"),
                "ML Confidence": classification_details.get("confidence", "-"),
                "Alert Level": alert.get("alert_level", "-"),
                "Triggered Symptoms": ", ".join(triggered) if triggered else "-",
                "Top Baseline Spike": max_metric(anomaly.get("baseline_deviation_%") or {}, "%"),
                "Top Z-score": max_metric(anomaly.get("z_scores") or {}),
                "Top EWMA Spike": max_metric(anomaly.get("ewma_deviation_%") or {}, "%"),
                "Top OPD Rate Spike": max_metric(anomaly.get("opd_rate_deviation_%") or {}, "%"),
            }
        )
    return rows


def alert_language_choice(value: str) -> tuple[str, list[str]]:
    choices = {
        "Auto by state": ("auto", ["tamil", "kannada"]),
        "Tamil": ("tamil", ["tamil"]),
        "Kannada": ("kannada", ["kannada"]),
        "English": ("english", ["english"]),
        "Tamil + Kannada": ("tamil", ["tamil", "kannada"]),
    }
    return choices[value]


def module3_alert_languages(records: list[dict[str, Any]], fallback_language: str) -> tuple[str, list[str]]:
    languages: list[str] = []
    for record in records:
        state = str(record.get("state") or "").strip().lower()
        if state == "tamil nadu":
            language = "tamil"
        elif state == "karnataka":
            language = "kannada"
        else:
            language = fallback_language
        if language not in languages:
            languages.append(language)
    if not languages:
        languages.append(fallback_language)
    return languages[0], languages


def state_alert_language(item_or_alert: dict[str, Any], selected_language: str) -> str:
    fallback_language = "english"
    if selected_language.startswith("auto:"):
        fallback_language = selected_language.split(":", 1)[1] or "english"
        selected_language = "auto"

    if selected_language != "auto":
        return selected_language

    alert = item_or_alert.get("alert") or item_or_alert
    state = str(alert.get("state") or "").strip().lower()
    if state == "karnataka":
        return "kannada"
    if state == "tamil nadu":
        return "tamil"
    return fallback_language


def apply_state_language_filter(result: dict[str, Any], fallback_language: str) -> dict[str, Any]:
    for item in result.get("results", []):
        preferred = state_alert_language(item, f"auto:{fallback_language}")

        variants = item.get("tts_variants") or {}
        if preferred in variants:
            item["tts_text"] = variants[preferred]
            item["tts_variants"] = {preferred: variants[preferred]}

        sarvam_ai = item.get("sarvam_ai") or {}
        audio_variants = sarvam_ai.get("tts_audio_variants") or {}
        if preferred in audio_variants:
            sarvam_ai["tts_audio_variants"] = {preferred: audio_variants[preferred]}
            sarvam_ai["tts_audio"] = audio_variants[preferred]
    return result


def compact_surveillance_context(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    context = []
    for item in results:
        anomaly = item.get("anomaly") or {}
        alert = item.get("alert") or {}
        context.append(
            {
                "district": item.get("district"),
                "state": alert.get("state") or "",
                "status": item.get("status"),
                "risk_score": anomaly.get("risk_score", 0),
                "alert_level": alert.get("alert_level", "NO ALERT"),
                "likely_disease": item.get("classification") or "-",
                "triggered_symptoms": anomaly.get("triggered_symptoms") or [],
                "recommended_action": alert.get("recommended_action", ""),
            }
        )
    return context


def local_surveillance_answer(
    question: str,
    results: list[dict[str, Any]],
    language: str,
) -> str:
    alerts = [item for item in results if item.get("alert")]
    critical = [
        item for item in alerts if (item.get("alert") or {}).get("alert_level") == "CRITICAL"
    ]

    def disease_name(item: dict[str, Any]) -> str:
        classification = item.get("classification") or "UNKNOWN CLUSTER"
        return DISEASE_TEXT[language].get(classification, classification)

    status_lines = []
    for item in results:
        anomaly = item.get("anomaly") or {}
        alert = item.get("alert") or {}
        level = alert.get("alert_level", "NO ALERT")
        disease = disease_name(item) if alert else "-"
        status_lines.append(
            f"{item.get('district')}: {level}, score {anomaly.get('risk_score', 0)}, {disease}"
        )

    wants_status = any(
        term in question.lower()
        for term in ["status", "each district", "all district", "district"]
    )

    if language == "tamil":
        if not alerts:
            return "இந்த வாரம் ஆதாரபூர்வமான நோய் பரவல் எச்சரிக்கை இல்லை."
        header = (
            f"இந்த வாரம் {len(alerts)} மாவட்டங்களில் எச்சரிக்கை உள்ளது; "
            f"{len(critical)} மாவட்டங்கள் CRITICAL நிலையில் உள்ளன."
        )
        details = "\n".join(status_lines if wants_status else status_lines[:5])
        return f"{header}\n{details}"

    if language == "kannada":
        if not alerts:
            return "ಈ ವಾರ ಸಾಕ್ಷ್ಯಾಧಾರಿತ ರೋಗ ಹರಡುವಿಕೆ ಎಚ್ಚರಿಕೆ ಇಲ್ಲ."
        header = (
            f"ಈ ವಾರ {len(alerts)} ಜಿಲ್ಲೆಗಳಲ್ಲಿ ಎಚ್ಚರಿಕೆ ಇದೆ; "
            f"{len(critical)} ಜಿಲ್ಲೆಗಳು CRITICAL ಮಟ್ಟದಲ್ಲಿವೆ."
        )
        details = "\n".join(status_lines if wants_status else status_lines[:5])
        return f"{header}\n{details}"

    if not alerts:
        return "No evidence-based outbreak alert was generated this week."
    header = (
        f"There are {len(alerts)} alert district(s) this week; "
        f"{len(critical)} are CRITICAL."
    )
    details = "\n".join(status_lines if wants_status else status_lines[:5])
    return f"{header}\n{details}"


def surveillance_assistant_answer(
    *,
    question: str,
    results: list[dict[str, Any]],
    language: str,
    sarvam_gateway: SarvamGateway,
    use_sarvam: bool,
) -> str:
    if use_sarvam and sarvam_gateway.is_configured:
        try:
            response = sarvam_gateway.surveillance_query(
                question=question,
                district_context=compact_surveillance_context(results),
                language=language,
            )
            if response:
                return response
        except RuntimeError as exc:
            return (
                local_surveillance_answer(question, results, language)
                + f"\n\nSarvam query fallback: {exc}"
            )
    return local_surveillance_answer(question, results, language)


def summarize_intake(records: list[dict[str, Any]]) -> dict[str, Any]:
    states = sorted({str(record.get("state") or "Unknown") for record in records})
    weeks = sorted({str(record.get("week") or "Unspecified") for record in records})
    opd_total = sum(int(record.get("total_opd_visits") or 0) for record in records)
    return {
        "district_count": len(records),
        "states": ", ".join(states),
        "weeks": ", ".join(weeks),
        "opd_total": opd_total,
    }


def render_intake_panel(records: list[dict[str, Any]]) -> None:
    summary = summarize_intake(records)
    render_section_kicker("Weekly surveillance intake")
    st.markdown(
        """
        <div class="workflow-strip">
            <div><span>1</span> Load weekly district JSON</div>
            <div><span>2</span> Score anomaly signals</div>
            <div><span>3</span> Classify outbreak pattern</div>
            <div><span>4</span> Review DHO alerts</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    render_metric_cards(
        [
            {
                "label": "Loaded Districts",
                "value": summary["district_count"],
                "note": f"States: {summary['states']}",
            },
            {"label": "Week", "value": summary["weeks"], "note": "Input reporting period"},
            {
                "label": "OPD Visits",
                "value": f"{summary['opd_total']:,}",
                "note": "Total weekly footfall",
            },
        ]
    )


def render_result_card(
    item: dict[str, Any],
    *,
    selected_language: str,
    autoplay_audio: bool = False,
) -> None:
    anomaly = item.get("anomaly") or {}
    alert = item.get("alert")
    display_language = state_alert_language(item, selected_language)
    tts_variants = item.get("tts_variants") or {}
    tts_text = tts_variants.get(display_language) or item.get("tts_text")
    insufficient = item.get("insufficient_data_message")
    score = int(anomaly.get("risk_score", 0) or 0)

    classification_details = item.get("classification_details") or {}
    method = classification_details.get("method", "unknown")
    level = (alert or {}).get("alert_level", risk_tone(score))
    render_district_shell(
        district=str(item.get("district", "Unknown district")),
        score=score,
        level=level,
        disease=item.get("classification") or "No outbreak pattern",
        method=method,
    )

    with st.container():
        quick_cols = st.columns([1, 1, 1])
        quick_cols[0].metric("Risk", score)
        quick_cols[1].metric("Level", level)
        quick_cols[2].metric("Language", LANGUAGE_LABELS.get(display_language, display_language))

        if insufficient:
            st.warning(insufficient)
            return

        confidence = classification_details.get("confidence")
        confidence_text = f" | ML confidence: {confidence}" if confidence is not None else ""
        st.caption(
            f"Classification: {item.get('classification') or 'No outbreak pattern'} "
            f"| Method: {method}{confidence_text}"
        )

        triggered = anomaly.get("triggered_symptoms") or []
        if triggered:
            st.markdown(
                "<div class='signal-line'>"
                + "".join(f"<span>{symptom}</span>" for symptom in triggered)
                + "</div>",
                unsafe_allow_html=True,
            )

        evidence_columns = st.columns(4)
        evidence_columns[0].metric(
            "Baseline Spike",
            max_metric(anomaly.get("baseline_deviation_%") or {}, "%"),
        )
        evidence_columns[1].metric("Z-score", max_metric(anomaly.get("z_scores") or {}))
        evidence_columns[2].metric(
            "EWMA Spike",
            max_metric(anomaly.get("ewma_deviation_%") or {}, "%"),
        )
        evidence_columns[3].metric(
            "OPD Rate Spike",
            max_metric(anomaly.get("opd_rate_deviation_%") or {}, "%"),
        )

        signal_points = anomaly.get("signal_points") or {}
        if signal_points:
            signal_data = signal_rows(signal_points)
            if signal_data:
                st.caption("Risk score evidence")
                st.bar_chart(signal_data, x="Signal", y="Points")

        probabilities = classification_details.get("probabilities") or {}
        if probabilities:
            probability_rows = [
                {"Disease": disease, "Probability": probability}
                for disease, probability in sorted(
                    probabilities.items(),
                    key=lambda item: item[1],
                    reverse=True,
                )
            ]
            st.caption("ML disease probabilities")
            st.bar_chart(probability_rows, x="Disease", y="Probability")

        if alert:
            st.markdown("#### Officer briefing")
            st.write(alert["anomaly_summary"])
            localized_action = DHO_ACTIONS[display_language].get(
                alert["alert_level"],
                alert["recommended_action"],
            )
            st.info(localized_action)
            if alert.get("ai_briefing"):
                st.success(alert["ai_briefing"])

            with st.expander("Alert JSON"):
                st.json(alert)

        if tts_text:
            with st.expander(f"DHO TTS Text ({LANGUAGE_LABELS.get(display_language, display_language)})"):
                st.write(tts_text)

        sarvam_ai = item.get("sarvam_ai") or {}
        grounding = sarvam_ai.get("grounding") or {}
        if grounding:
            with st.expander("Grounding"):
                st.caption(
                    f"{grounding.get('strategy')} | {grounding.get('source_count', 0)} sources"
                )
                st.write(grounding.get("context_text"))

        audio_variants = sarvam_ai.get("tts_audio_variants") or {}
        selected_audio = audio_variants.get(display_language) or sarvam_ai.get("tts_audio", {})
        if selected_audio.get("path"):
            st.audio(selected_audio["path"], autoplay=autoplay_audio)

        if sarvam_ai.get("briefing_error") or sarvam_ai.get("translation_error"):
            with st.expander("Sarvam diagnostics"):
                st.json(sarvam_ai)


def render_district_details_tab(
    results: list[dict[str, Any]],
    *,
    sarvam_gateway: SarvamGateway,
    use_sarvam: bool,
) -> None:
    render_section_kicker("DHO copilot")
    st.caption("Ask about outbreaks, risk districts, or the status of each district using text or voice.")

    if "module3_query" not in st.session_state:
        st.session_state.module3_query = "Are there any outbreaks? Tell me the status of each district."
    if "module3_answer" not in st.session_state:
        st.session_state.module3_answer = ""
    if "module3_transcript" not in st.session_state:
        st.session_state.module3_transcript = ""

    left, right = st.columns([0.92, 1.08])
    with left:
        response_language = st.selectbox(
            "Response language",
            ["english", "tamil", "kannada"],
            format_func=lambda item: LANGUAGE_LABELS[item],
            key="module3_response_language",
        )
        voice_file = st.file_uploader(
            "Voice question for Sarvam STT",
            type=["wav", "mp3", "m4a", "webm"],
            key="module3_voice_question",
        )
        if st.button("Transcribe Voice Question", disabled=not use_sarvam or voice_file is None):
            try:
                transcript = sarvam_gateway.transcribe_audio_bytes(
                    voice_file.getvalue(),
                    voice_file.name,
                    response_language,
                )
                st.session_state.module3_transcript = transcript
                st.session_state.module3_query = transcript or st.session_state.module3_query
            except RuntimeError as exc:
                st.error(str(exc))

        question = st.text_area(
            "Ask Module 3",
            value=st.session_state.module3_query,
            height=126,
            key="module3_question_input",
        )
        speak_response = st.checkbox(
            "Generate voice reply with Sarvam TTS",
            value=False,
            disabled=not use_sarvam,
        )
        if st.button("Get Proactive Response", type="primary", use_container_width=True):
            st.session_state.module3_query = question
            st.session_state.module3_answer = surveillance_assistant_answer(
                question=question,
                results=results,
                language=response_language,
                sarvam_gateway=sarvam_gateway,
                use_sarvam=use_sarvam,
            )
            st.session_state.module3_answer_audio = None
            if speak_response and sarvam_gateway.is_configured:
                audio_path = Path("audio_alerts") / f"module3-query-{response_language}.wav"
                st.session_state.module3_answer_audio = sarvam_gateway.synthesize_alert_audio(
                    st.session_state.module3_answer,
                    response_language,
                    audio_path,
                )

    with right:
        st.markdown(
            """
            <div class="assistant-card">
                <div class="pulse-row"><span class="pulse-dot"></span>DHO assistant ready</div>
                <p>Use this panel during the demo to answer officer questions from the active surveillance run.</p>
            </div>
            """,
            unsafe_allow_html=True,
        )
        if st.session_state.module3_transcript:
            st.caption("Transcribed voice question")
            st.info(st.session_state.module3_transcript)
        if st.session_state.module3_answer:
            st.markdown("#### Response")
            st.write(st.session_state.module3_answer)
            audio_info = st.session_state.get("module3_answer_audio") or {}
            if audio_info.get("path"):
                st.audio(audio_info["path"])
        else:
            st.info("Try: Which districts need immediate DHO review?")

    render_section_kicker("District status")
    st.dataframe(compact_surveillance_context(results), use_container_width=True, hide_index=True)


def render_notification_workflow(
    alert: dict[str, Any],
    *,
    store: SurveillanceStore,
    selected_language: str,
) -> None:
    display_language = state_alert_language(alert, selected_language)
    dho_message = generate_dho_mobile_message(alert, display_language)
    citizen_message = generate_citizen_advisory(alert, display_language)

    st.caption("DHO mobile alert")
    st.write(dho_message)
    dho_key = f"dho-console-{alert['alert_id']}-{display_language}"
    if st.button("Log DHO Alert", key=dho_key):
        notification_id = store.save_notification(
            alert_id=alert["alert_id"],
            district=alert["district"],
            audience="dho",
            channel="dashboard",
            language=display_language,
            status="dho_alert_logged",
            message=dho_message,
            metadata={"approved_by_dho_code": True, "real_send": False},
        )
        st.success(f"DHO alert logged in notification outbox #{notification_id}.")

    st.caption("Citizen advisory")
    st.write(citizen_message)
    citizen_key = f"citizen-console-{alert['alert_id']}-{display_language}"
    approve_disabled = alert.get("alert_level") != "CRITICAL"
    if st.button("Approve Citizen Alert", key=citizen_key, disabled=approve_disabled):
        notification_id = store.save_notification(
            alert_id=alert["alert_id"],
            district=alert["district"],
            audience="citizens",
            channel="citizen_advisory_queue",
            language=display_language,
            status="approved_for_citizen_alert",
            message=citizen_message,
            metadata={
                "approved_by_dho_code": True,
                "mass_send": False,
                "real_send": False,
                "requires_sms_gateway_before_real_broadcast": True,
            },
        )
        st.success(
            f"Citizen advisory approved in outbox #{notification_id}. "
            "No real citizen SMS was sent."
        )
    if alert.get("alert_level") != "CRITICAL":
        st.caption("Citizen alert approval is enabled only for CRITICAL alerts.")


def render_dho_console(
    results: list[dict[str, Any]],
    *,
    store: SurveillanceStore,
    selected_language: str,
) -> None:
    expected_code = os.getenv("DHO_ACCESS_CODE", "demo-dho-104")
    access_code = st.text_input("DHO access code", type="password")
    if not os.getenv("DHO_ACCESS_CODE"):
        st.caption("Prototype access code: demo-dho-104")

    if not access_code:
        st.info("Enter the DHO access code to enable notification controls.")
        return
    if not hmac.compare_digest(access_code, expected_code):
        st.error("Invalid DHO access code.")
        return

    st.success("DHO console unlocked.")
    st.info("This prototype logs DHO and citizen alert approvals. No real SMS is sent.")
    critical_alerts = [
        item for item in results if (item.get("alert") or {}).get("alert_level") == "CRITICAL"
    ]
    st.metric("Critical Alerts Requiring Review", len(critical_alerts))

    if not critical_alerts:
        st.info("No CRITICAL alerts available for citizen SMS approval.")
        return

    for item in critical_alerts:
        alert = item["alert"]
        with st.container(border=True):
            st.subheader(f"{alert['district']} - {alert['likely_disease']}")
            st.caption(f"Alert ID: {alert['alert_id']} | Risk score: {alert['risk_score']}")
            render_notification_workflow(
                alert,
                store=store,
                selected_language=selected_language,
            )


def render_database_tab(store: SurveillanceStore) -> None:
    counts = store.counts()
    render_database_intro()
    render_metric_cards(
        [
            {"label": "Stored Runs", "value": counts["runs"], "note": "Weekly analyses archived"},
            {"label": "Stored Records", "value": counts["records"], "note": "District input rows"},
            {"label": "Stored Alerts", "value": counts["alerts"], "note": "Generated DHO alerts"},
            {"label": "Critical Alerts", "value": counts["critical_alerts"], "note": "Need fastest review"},
            {"label": "Notifications", "value": counts["notifications"], "note": "Outbox events"},
        ]
    )

    render_section_kicker("Recent runs")
    runs = store.recent_runs(limit=10)
    if runs:
        st.dataframe(runs, use_container_width=True, hide_index=True)
    else:
        st.info("No stored runs yet.")

    render_section_kicker("Recent alerts")
    alerts = store.recent_alerts(limit=20)
    if alerts:
        st.dataframe(alerts, use_container_width=True, hide_index=True)
    else:
        st.info("No stored alerts yet.")

    render_section_kicker("Notification outbox")
    notifications = store.recent_notifications(limit=20)
    if notifications:
        st.dataframe(notifications, use_container_width=True, hide_index=True)
    else:
        st.info("No notification events yet.")


def build_gateway(effective_sarvam_key: str, base_config: SarvamConfig) -> SarvamGateway:
    if not effective_sarvam_key:
        return SarvamGateway(base_config)
    return SarvamGateway(
        SarvamConfig(
            api_key=effective_sarvam_key,
            base_url=base_config.base_url,
            chat_model=base_config.chat_model,
            translate_model=base_config.translate_model,
            tts_model=base_config.tts_model,
            tts_speaker=base_config.tts_speaker,
        )
    )


def main() -> None:
    st.set_page_config(
        page_title="Arogya Module 3 | Disease Surveillance",
        page_icon="🩺",
        layout="wide",
    )
    inject_theme()

    base_config = SarvamConfig.from_env()

    with st.sidebar:
        st.markdown("<div class='sidebar-brand'>Arogya Module 3</div>", unsafe_allow_html=True)
        st.caption("Disease surveillance command center")
        st.divider()

        st.header("Surveillance data")
        uploaded_file = st.file_uploader(
            "Upload weekly district JSON",
            type=["json"],
            help="Use either a list of district records or an object with weekly_health_data.",
        )
        use_sample = st.toggle("Use built-in sample", value=uploaded_file is None)

        st.header("AI settings")
        sarvam_api_key = st.text_input(
            "Sarvam API key",
            type="password",
            value="",
            placeholder="Optional for live briefing, STT, and TTS",
            help="The deterministic surveillance engine works offline. Sarvam adds live LLM, STT, TTS, and translation calls.",
        )
        effective_sarvam_key = sarvam_api_key.strip() or (base_config.api_key or "")
        use_sarvam = bool(effective_sarvam_key)
        if use_sarvam:
            st.success("Sarvam AI enabled.")
        else:
            st.info("Offline mode: deterministic scoring and local alert text.")

        fallback_language = st.selectbox(
            "Fallback language",
            ["english", "tamil", "kannada"],
            format_func=lambda item: LANGUAGE_LABELS[item],
            help="Used when a record is outside Tamil Nadu or Karnataka.",
        )
        language_mode = st.selectbox(
            "Alert language",
            ["Auto by state", "Tamil", "Kannada", "English", "Tamil + Kannada"],
            help="Auto uses Tamil for Tamil Nadu and Kannada for Karnataka.",
        )
        generate_audio = st.toggle("Generate DHO audio", value=False, disabled=not use_sarvam)
        autoplay_audio = st.toggle("Autoplay first alert audio", value=False, disabled=not generate_audio)
        use_grounding = st.toggle("Use local grounding", value=True)

        historical_rag = st.text_area(
            "Historical outbreak context",
            value="",
            height=94,
            placeholder="Optional DHO notes, past clusters, weather context, or field intelligence.",
        )

        with st.expander("Sarvam models used"):
            for capability, details in SARVAM_MODEL_SELECTION.items():
                st.write(f"**{capability}**: `{details['model']}`")
                st.caption(details["why"])

    try:
        if uploaded_file is not None and not use_sample:
            payload = parse_uploaded_json(uploaded_file)
        else:
            payload = load_sample_data()
        records = normalize_payload(payload)
    except Exception as exc:
        st.error(f"Unable to load surveillance JSON: {exc}")
        return

    sarvam_gateway = build_gateway(effective_sarvam_key, base_config)
    store = SurveillanceStore()
    engine = DiseaseSurveillanceEngine(sarvam_gateway=sarvam_gateway, store=store)
    session_id = st.session_state.get("module3_session_id")
    if not session_id:
        session_id = f"module3-{uuid.uuid4()}"
        st.session_state.module3_session_id = session_id

    if use_sarvam and not sarvam_gateway.is_configured:
        st.warning("Sarvam AI is enabled, but no API key is configured.")

    render_module3_hero(use_sarvam=use_sarvam, district_count=len(records))
    render_intake_panel(records)

    language_seed, state_languages = module3_alert_languages(records, fallback_language)
    selected_language_seed, selected_alert_languages = alert_language_choice(language_mode)
    if selected_language_seed == "auto":
        dho_language = language_seed
        alert_languages = state_languages
        display_language = f"auto:{fallback_language}"
    else:
        dho_language = selected_language_seed
        alert_languages = selected_alert_languages
        display_language = selected_language_seed

    analyze = st.button(
        "Analyze District Data",
        type="primary",
        use_container_width=True,
    )
    cached_result = st.session_state.get("module3_last_result")
    cached_count = len((cached_result or {}).get("results", []))

    if analyze or "module3_last_result" not in st.session_state or cached_count != len(records):
        with st.spinner("Analyzing anomaly signals, classifying outbreak patterns, and preparing DHO alerts..."):
            st.session_state.module3_last_result = engine.process_weekly_data(
                records,
                current_week=None,
                dho_language=dho_language,
                alert_languages=alert_languages,
                session_id=session_id,
                use_sarvam=use_sarvam,
                generate_audio=generate_audio,
                historical_outbreak_rag=historical_rag or None,
                use_grounding=use_grounding,
            )
        if display_language.startswith("auto:"):
            st.session_state.module3_last_result = apply_state_language_filter(
                st.session_state.module3_last_result,
                fallback_language,
            )

    result = st.session_state.module3_last_result
    if display_language.startswith("auto:"):
        result = apply_state_language_filter(result, fallback_language)
    results = result["results"]
    alerts = [item for item in results if item.get("alert")]
    critical = [
        item
        for item in results
        if (item.get("alert") or {}).get("alert_level") == "CRITICAL"
    ]

    render_metric_cards(
        [
            {"label": "Districts", "value": len(results), "note": "Weekly records processed"},
            {"label": "Alerts", "value": len(alerts), "note": "Evidence-based escalations"},
            {"label": "Critical", "value": len(critical), "note": "Immediate DHO review"},
            {"label": "Session", "value": result["session_id"][:8], "note": "Audit identifier"},
            {"label": "Alert Lang", "value": language_mode, "note": "Multilingual DHO-ready output"},
        ]
    )

    details_tab, alerts_tab, dho_tab, database_tab, raw_tab = st.tabs(
        ["Overview", "Alert Review", "DHO Console", "Audit Database", "Raw Output"]
    )

    with details_tab:
        render_district_details_tab(
            results,
            sarvam_gateway=sarvam_gateway,
            use_sarvam=use_sarvam,
        )

        render_section_kicker("Risk overview")
        rows = result_rows(results)
        st.dataframe(rows, use_container_width=True, hide_index=True)

        chart_rows = [
            {
                "district": row["District"],
                "risk_score": row["Risk Score"],
            }
            for row in rows
        ]
        if chart_rows:
            st.bar_chart(chart_rows, x="district", y="risk_score")

        signal_totals: dict[str, int | float] = {}
        for item in results:
            signal_points = (item.get("anomaly") or {}).get("signal_points") or {}
            for key, value in signal_points.items():
                signal_totals[key] = signal_totals.get(key, 0) + value
        total_rows = signal_rows(signal_totals)
        if total_rows:
            render_section_kicker("Signal contribution across districts")
            st.bar_chart(total_rows, x="Signal", y="Points")

    with alerts_tab:
        render_section_kicker("District alert cards")
        for index, item in enumerate(results):
            render_result_card(
                item,
                selected_language=display_language,
                autoplay_audio=autoplay_audio and index == 0,
            )

    with dho_tab:
        render_dho_console(results, store=store, selected_language=display_language)

    with database_tab:
        render_database_tab(store)

    with raw_tab:
        st.json(result)


if __name__ == "__main__":
    main()
