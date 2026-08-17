"""
VoiceIQ Real-Time Agent Server

Architecture:
  Browser ←→ FastAPI WebSocket ←→ Deepgram STT (streaming)
                                 ←→ Groq LLM (streaming)
                                 ←→ Smallest AI TTS (REST, proven reliable)

Audio flows as raw bytes (binary WS frames).
LLM tokens are buffered into sentences and pipelined to TTS
so the user hears the first sentence while the LLM generates the next.
"""
import asyncio
import json
import logging
import time
import re
from pathlib import Path

import websockets
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# Load .env from project root (voiceIQ/)
_PROJECT_ROOT = Path(__file__).parent.parent.parent.parent
load_dotenv(_PROJECT_ROOT / ".env")

from voiceiq.config import get_settings
from voiceiq.orchestrator import OutboundSalesOrchestrator, InboundSalesOrchestrator
from voiceiq.models import LeadProfile
from voiceiq.voice_providers import SmallestAiTts
from voiceiq.tool_clients import MockSalesTools, ToolBroker
from voiceiq.filler import FillerAudioController

logger = logging.getLogger("voiceiq.server")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)

# ─── FastAPI App ───────────────────────────────────────────────────────────────

app = FastAPI(title="VoiceIQ Agent API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Serve frontend static files
_FRONTEND_DIR = _PROJECT_ROOT / "frontend"
if _FRONTEND_DIR.exists():
    app.mount("/app", StaticFiles(directory=str(_FRONTEND_DIR), html=True), name="frontend")


# ─── Voice Catalog ─────────────────────────────────────────────────────────────

class VoiceOption(BaseModel):
    id: str
    name: str
    description: str
    language: str
    gender: str

VOICE_CATALOG = [
    VoiceOption(id="kaustubh", name="Kaustubh", description="Warm, articulate, balanced corporate support voice", language="en, hi", gender="Male"),
    VoiceOption(id="vikram", name="Vikram", description="Deep, authoritative, calm customer care tone", language="en, hi", gender="Male"),
    VoiceOption(id="vedant", name="Vedant", description="Friendly, natural conversational tone", language="hi, en +7", gender="Male"),
    VoiceOption(id="ishan", name="Ishan", description="Smooth, articulate cadence for modern tech", language="en, hi", gender="Male"),
    VoiceOption(id="samarth", name="Samarth", description="Upbeat, empathetic, highly engaging voice", language="en, hi", gender="Male"),
    VoiceOption(id="dhruv", name="Dhruv", description="Composed, patient tone ideal for de-escalation", language="en, hi", gender="Male"),
    VoiceOption(id="karan", name="Karan", description="Natural code-mixing cadence across languages", language="hi, en, mr, pa", gender="Male"),
    VoiceOption(id="yash", name="Yash", description="Confident, clear, well-paced delivery", language="en, hi", gender="Male"),
    VoiceOption(id="zoya", name="Zoya", description="Extremely soothing, top-rated support voice", language="en, hi", gender="Female"),
    VoiceOption(id="aditi", name="Aditi", description="Supportive, polite, professional care tone", language="en, hi", gender="Female"),
    VoiceOption(id="meera", name="Meera", description="Patient, empathetic tone for handling complaints", language="en, hi", gender="Female"),
    VoiceOption(id="tanvi", name="Tanvi", description="Clear, bright, articulate cadence", language="en, hi", gender="Female"),
    VoiceOption(id="khushi", name="Khushi", description="Friendly, inviting, upbeat support voice", language="en, hi", gender="Female"),
    VoiceOption(id="kiara", name="Kiara", description="Modern, excellent code-mixed pronunciation", language="en, hi", gender="Female"),
    VoiceOption(id="radhika", name="Radhika", description="Calm, reassuring, authoritative service tone", language="en, hi", gender="Female"),
    VoiceOption(id="naina", name="Naina", description="Crisp, clear and concise delivery", language="en, hi", gender="Female"),
    VoiceOption(id="aadya", name="Aadya", description="Versatile voice supporting regional languages", language="hi, en +regional", gender="Female"),
    VoiceOption(id="sayali", name="Sayali", description="Marathi-accented female", language="hi, en, mr", gender="Female"),
    VoiceOption(id="sridhar", name="Sridhar", description="Telugu/South-accented male", language="hi, en, te, ta, ml", gender="Male"),
    VoiceOption(id="nandini", name="Nandini", description="Kannada-accented female", language="hi, en, kn, ta", gender="Female"),
    VoiceOption(id="gurpreet", name="Gurpreet", description="Punjabi-accented male", language="hi, en, pa", gender="Male"),
    VoiceOption(id="harleen", name="Harleen", description="Punjabi-accented female", language="hi, en, pa", gender="Female"),
    VoiceOption(id="malcolm", name="Malcolm", description="Crisp, neutral US corporate voice", language="en-US", gender="Male"),
    VoiceOption(id="albus", name="Albus", description="Deep, mature US accent", language="en-US", gender="Male"),
]


@app.get("/voices", response_model=list[VoiceOption])
async def get_voices():
    return VOICE_CATALOG


# ─── Helpers ───────────────────────────────────────────────────────────────────

def extract_ready_chunk(buffer: str) -> tuple[str | None, str]:
    """
    Extract the first ready clause or sentence from token buffer.
    Triggers on commas, semicolons, dashes, or sentence ends as soon as chunk has >=12 chars or 3+ words.
    Returns (ready_chunk, remaining_buffer).
    """
    parts = re.split(r'(?<=[.!?,;:—])\s+', buffer.strip())
    if len(parts) <= 1:
        return None, buffer

    chunk = ""
    for i, part in enumerate(parts[:-1]):
        chunk = (chunk + " " + part).strip() if chunk else part
        is_sentence_end = bool(re.search(r'[.!?]$', chunk))
        if len(chunk) >= 12 or len(chunk.split()) >= 3 or is_sentence_end:
            remaining = " ".join(parts[i+1:])
            return chunk, remaining

    return None, buffer

# Tool names that must never be spoken aloud
_TOOL_NAME_PATTERN = re.compile(
    r'\b(log_lead|log_open_question|log_call_outcome|identify_customer_by_phone|create_issue|'  
    r'get_priority|set_priority|post_comment|pending_task_by_person|fetch_issues_by_person)\b',
    re.IGNORECASE,
)

def clean_text_for_tts(text: str) -> str:
    """Remove markdown and special characters that confuse the TTS engine."""
    # Remove bold/italic asterisks and underscores
    text = re.sub(r'[*_]+', '', text)
    # Remove markdown headers
    text = re.sub(r'#+\s*', '', text)
    # Remove brackets, angle-brackets, and JSON curly braces
    text = re.sub(r'[\[\]\<\>\{\}]', '', text)
    # Strip the literal END CALL marker so it isn't spoken
    text = text.replace('END CALL', '')
    # Strip any leaked tool/function names (e.g. "I'll call log_call_outcome...")
    text = _TOOL_NAME_PATTERN.sub('', text)
    # Strip snake_case function-call patterns: word(... or word_word(
    text = re.sub(r'\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\s*\(', '', text)
    # Remove standalone dashes, keep hyphenated words
    text = re.sub(r'\s+-\s+', ' ', text)
    # Clean up multiple spaces
    text = re.sub(r'\s+', ' ', text).strip()
    return text


async def build_tool_broker() -> ToolBroker:
    settings = get_settings()
    filler = FillerAudioController(settings.voiceiq_filler_audio_dir, enabled=False)
    return ToolBroker(MockSalesTools(), filler)


# ─── WebSocket Call Handler ────────────────────────────────────────────────────

@app.websocket("/ws/call")
async def websocket_call(websocket: WebSocket):
    await websocket.accept()
    settings = get_settings()
    logger.info("WebSocket connection accepted")

    try:
        # ── 1. Wait for start config from frontend ──
        init_msg = await asyncio.wait_for(websocket.receive_json(), timeout=30)
        voice_id = init_msg.get("voice_id", "kaustubh")
        mode = init_msg.get("mode", "outbound")
        logger.info(f"Call started: mode={mode}, voice={voice_id}")

        # ── 2. Build agent + TTS ──
        tools = await build_tool_broker()

        if mode == "outbound":
            lead = LeadProfile(
                name=init_msg.get("lead_name", "there"),
                role=init_msg.get("lead_role", "Engineering Leader"),
                company_size=init_msg.get("company_size", "500-1000"),
                industry=init_msg.get("industry", "Enterprise Software"),
            )
            agent = OutboundSalesOrchestrator(tools, lead=lead)
        else:
            agent = InboundSalesOrchestrator(tools)

        # REST TTS — proven reliable for all synthesis
        tts = SmallestAiTts(settings)
        settings.smallest_tts_voice = voice_id
        await tts.connect()

        try:
            # ── 3. Send initial greeting ──
            greeting = await agent.start()
            logger.info(f"[AGENT] {greeting}")
            await websocket.send_json({"type": "agent_text", "text": greeting})
            await websocket.send_json({"type": "status", "status": "speaking"})

            try:
                audio_bytes = await tts.synthesize(greeting)
                await websocket.send_bytes(audio_bytes)
            except Exception as e:
                logger.error(f"TTS greeting error: {e}")

            # Tell browser greeting is done — it will signal ready to listen
            await websocket.send_json({"type": "audio_end"})

            # ── 4. Main conversation loop ──
            while True:
                # Wait for browser to signal it's ready (greeting finished playing)
                # or just start listening (browser sends audio when ready)
                transcript = await _listen_turn(websocket, settings)
                if transcript is None:
                    break  # Client disconnected
                if not transcript:
                    # Empty transcript = no speech detected, loop back to listen
                    logger.info("[LISTEN] No speech detected, re-listening")
                    continue

                logger.info(f"[CUSTOMER] {transcript}")
                await websocket.send_json({"type": "customer_text", "text": transcript})
                await websocket.send_json({"type": "status", "status": "thinking"})

                # Stream LLM → sentence buffer → TTS → browser
                should_end = await _agent_respond(websocket, agent, tts, transcript)

                await websocket.send_json({"type": "status", "status": "idle"})
                
                if should_end:
                    logger.info("Agent requested to end the call.")
                    await websocket.send_json({"type": "end_call"})
                    break

        finally:
            await tts.close()

    except WebSocketDisconnect:
        logger.info("Client disconnected")
    except Exception as e:
        logger.error(f"Call error: {e}", exc_info=True)


async def _listen_turn(websocket: WebSocket, settings) -> str | None:
    """
    Listen for one user turn using Deepgram streaming STT.
    Returns the final transcript, empty string if no speech, or None if disconnected.
    """
    dg_url = (
        "wss://api.deepgram.com/v1/listen"
        "?model=nova-2"
        "&encoding=linear16"
        "&sample_rate=16000"
        "&endpointing=500"          # faster than original 800ms — saves ~300ms per turn
        "&interim_results=true"
        "&vad_events=true"
    )
    dg_headers = {"Authorization": f"Token {settings.deepgram_api_key}"}

    final_transcript = ""
    stop = asyncio.Event()
    listen_start = time.time()
    last_speech_time = 0.0  # 0 means no speech yet
    disconnected = False

    await websocket.send_json({"type": "status", "status": "listening"})

    try:
        async with websockets.connect(dg_url, additional_headers=dg_headers) as dg:

            async def _forward_audio():
                """Forward browser mic PCM → Deepgram."""
                nonlocal disconnected
                while not stop.is_set():
                    try:
                        msg = await asyncio.wait_for(websocket.receive(), timeout=0.1)
                        if "bytes" in msg:
                            await dg.send(msg["bytes"])
                        elif "text" in msg:
                            try:
                                ctrl = json.loads(msg["text"])
                                if ctrl.get("type") == "end_call":
                                    disconnected = True
                                    stop.set()
                                    return
                            except Exception:
                                pass
                    except asyncio.TimeoutError:
                        pass
                    except Exception:
                        disconnected = True
                        stop.set()
                        return

            async def _receive_transcripts():
                """Receive Deepgram results → update transcript."""
                nonlocal final_transcript, last_speech_time
                try:
                    while not stop.is_set():
                        raw = await dg.recv()
                        data = json.loads(raw)
                        msg_type = data.get("type")

                        if msg_type == "Results":
                            alts = data.get("channel", {}).get("alternatives", [])
                            if alts:
                                text = alts[0].get("transcript", "").strip()
                                if text:
                                    last_speech_time = time.time()
                                    await websocket.send_json({"type": "interim_text", "text": text})
                                if data.get("is_final") and text:
                                    final_transcript += text + " "

                            # speech_final = Deepgram's endpointing fired
                            if data.get("speech_final") and final_transcript.strip():
                                logger.info("[DG] speech_final")
                                stop.set()
                                return

                        elif msg_type == "UtteranceEnd":
                            if final_transcript.strip():
                                logger.info("[DG] UtteranceEnd")
                                stop.set()
                                return

                except Exception as e:
                    logger.debug(f"DG recv error: {e}")

            async def _timeout_watchdog():
                """Safety net: stop listening if too much time passes."""
                nonlocal last_speech_time
                while not stop.is_set():
                    await asyncio.sleep(0.3)
                    now = time.time()
                    elapsed = now - listen_start

                    if last_speech_time > 0:
                        # User has spoken — if 1.4s of silence since last speech, done
                        silence = now - last_speech_time
                        if silence > 1.4 and final_transcript.strip():
                            logger.info(f"[VAD] Silence timeout ({silence:.1f}s)")
                            stop.set()
                            return
                    else:
                        # No speech at all — give up after 8s
                        if elapsed > 8.0:
                            logger.info("[VAD] No speech timeout (8s)")
                            stop.set()
                            return

            fwd = asyncio.create_task(_forward_audio())
            rcv = asyncio.create_task(_receive_transcripts())
            wdg = asyncio.create_task(_timeout_watchdog())

            done, pending = await asyncio.wait(
                [fwd, rcv, wdg], return_when=asyncio.FIRST_COMPLETED
            )
            stop.set()

            # Clean shutdown
            for task in pending:
                task.cancel()
            try:
                await dg.send(json.dumps({"type": "CloseStream"}))
            except Exception:
                pass
            # Brief wait for any final results
            await asyncio.sleep(0.1)

    except Exception as e:
        logger.error(f"Deepgram connection error: {e}")

    if disconnected:
        return None

    result = final_transcript.strip()
    # Don't inject fake "I didn't catch that" — just return empty to re-listen
    return result


async def _agent_respond(
    websocket: WebSocket,
    agent,
    tts: SmallestAiTts,
    user_text: str,
) -> bool:
    """
    Stream LLM response → sentence buffer → TTS → browser.
    Returns True if the agent wants to end the call.
    """
    await websocket.send_json({"type": "status", "status": "speaking"})

    token_buffer = ""
    full_response = ""
    sentences_spoken = 0

    # Pre-compile JSON-fragment remover used in the hot path
    _json_fragment_re = re.compile(r'\{[^}]*\}|\{[^{}]*$|"\w+":\s*"[^"]*"', re.DOTALL)

    try:
        async for chunk in agent.handle_user_turn_stream(user_text):
            if not isinstance(chunk, str):
                continue
            token_buffer += chunk
            full_response += chunk

            # Only attempt chunk extraction once a punctuation boundary exists
            # (avoids running regex on every single token)
            if not re.search(r'[.!?,;:—]\s', token_buffer):
                continue

            # Strip JSON fragments from the accumulated buffer once per boundary
            sanitized_buffer = _json_fragment_re.sub('', token_buffer)

            # Extract ready clause/sentence from sanitized buffer
            while True:
                ready_chunk, remaining = extract_ready_chunk(sanitized_buffer)
                if not ready_chunk:
                    break
                sanitized_buffer = remaining
                token_buffer = remaining

                clean_chunk = ready_chunk.strip()
                if clean_chunk:
                    await websocket.send_json({"type": "agent_text", "text": clean_chunk})
                    await _synthesize_and_send(websocket, tts, clean_chunk)
                    sentences_spoken += 1

        # Flush remaining buffer
        remaining = re.sub(r'\{[^}]*\}', '', token_buffer, flags=re.DOTALL)
        remaining = re.sub(r'\{[^{}]*$', '', remaining)
        remaining = re.sub(r'"\w+":\s*"[^"]*"', '', remaining).strip()
        if remaining:
            await websocket.send_json({"type": "agent_text", "text": remaining})
            await _synthesize_and_send(websocket, tts, remaining)
            sentences_spoken += 1

    except Exception as e:
        logger.error(f"Agent response error: {e}", exc_info=True)
        fallback = "Sorry, I hit a snag. Could you repeat that?"
        await websocket.send_json({"type": "agent_text", "text": fallback})
        await _synthesize_and_send(websocket, tts, fallback)

    logger.info(f"[AGENT] {sentences_spoken} sentences spoken, {len(full_response)} chars")
    await websocket.send_json({"type": "audio_end"})
    
    should_end = "[END CALL]" in full_response
    if should_end:
        # Wait for the browser to finish playing the goodbye audio before
        # sending end_call. A goodbye line is typically 3-5s of audio;
        # 2.5s is safe margin on top of playback starting immediately.
        await asyncio.sleep(2.5)
    
    return should_end


async def _synthesize_and_send(
    websocket: WebSocket,
    tts: SmallestAiTts,
    text: str,
) -> None:
    """Synthesize text to audio and send as binary frame."""
    try:
        clean_text = clean_text_for_tts(text)
        
        # Safety Check 1: Must contain at least one letter or number
        if not re.search(r'[a-zA-Z0-9]', clean_text):
            return
            
        # Safety Check 2: Enforce trailing punctuation so the TTS knows to stop
        if not re.search(r'[.!?]$', clean_text.strip()):
            clean_text += "."
            
        t0 = time.time()
        audio = await tts.synthesize(clean_text)
        dt = time.time() - t0
        logger.info(f"[TTS] {len(text)} chars → {len(audio)} bytes in {dt:.2f}s")
        await websocket.send_bytes(audio)
    except Exception as e:
        logger.error(f"TTS synthesis failed: {e}")


# ─── Entrypoint ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "voiceiq.api.server:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
        log_level="info",
    )
