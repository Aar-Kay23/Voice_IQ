/**
 * VoiceIQ Frontend — Real-Time Voice Agent
 * 
 * Architecture:
 *   Microphone → AudioWorklet (downsample 48k→16k) → WebSocket → Server
 *   Server → Binary PCM chunks → AudioWorklet playback → Speakers
 *   Server → JSON messages → Transcript UI
 */

// ─── State ──────────────────────────────────────────────────────────────────

let ws = null;
let micContext = null;       // AudioContext for mic capture (16kHz)
let playContext = null;      // AudioContext for playback (24kHz — Smallest AI output rate)
let micStream = null;
let workletNode = null;
let isInCall = false;
let callStartTime = null;
let timerInterval = null;

// Audio playback queue for seamless PCM streaming
let audioQueue = [];
let isPlaying = false;
let playbackSampleRate = 24000;

// Mic mute state — mute while agent speaks to prevent echo pickup
let micMuted = false;
let endCallPending = false;

// Waveform visualization
let analyser = null;
let waveformAnimId = null;

// ─── DOM ────────────────────────────────────────────────────────────────────

const startBtn = document.getElementById('startBtn');
const stopBtn = document.getElementById('stopBtn');
const transcriptBox = document.getElementById('transcriptBox');
const statusText = document.getElementById('statusText');
const statusDot = document.getElementById('statusDot');
const statusCard = document.getElementById('statusCard');
const voiceSelect = document.getElementById('voiceSelect');
const connectionBadge = document.getElementById('connectionBadge');
const callTimer = document.getElementById('callTimer');
const waveformCanvas = document.getElementById('waveformCanvas');
const waveCtx = waveformCanvas.getContext('2d');

// ─── Voice Loading ──────────────────────────────────────────────────────────

async function loadVoices() {
    try {
        const res = await fetch('http://localhost:8000/voices');
        const voices = await res.json();
        voiceSelect.innerHTML = '';
        
        // Group by gender
        const males = voices.filter(v => v.gender === 'Male');
        const females = voices.filter(v => v.gender === 'Female');

        const addGroup = (label, items) => {
            const group = document.createElement('optgroup');
            group.label = label;
            items.forEach(v => {
                const opt = document.createElement('option');
                opt.value = v.id;
                opt.textContent = `${v.name} — ${v.description} [${v.language}]`;
                group.appendChild(opt);
            });
            voiceSelect.appendChild(group);
        };

        addGroup('Male Voices', males);
        addGroup('Female Voices', females);
    } catch (e) {
        console.error('Failed to load voices:', e);
        voiceSelect.innerHTML = '<option value="kaustubh">Kaustubh (Default)</option>';
    }
}

// ─── Transcript Rendering ───────────────────────────────────────────────────

function clearTranscript() {
    transcriptBox.innerHTML = '';
}

function addMessage(role, text, isInterim = false) {
    // Remove existing interim message
    const existing = document.getElementById('interim-msg');
    if (existing && !isInterim) existing.remove();

    if (isInterim) {
        if (existing) {
            existing.querySelector('.msg-text').textContent = text + '...';
        } else {
            const div = document.createElement('div');
            div.id = 'interim-msg';
            div.className = 'msg msg-interim';
            div.innerHTML = `<span class="msg-label">You</span><span class="msg-text">${text}...</span>`;
            transcriptBox.appendChild(div);
        }
    } else {
        const div = document.createElement('div');
        const cls = role === 'agent' ? 'msg-agent' : 'msg-customer';
        const label = role === 'agent' ? 'Agent' : 'You';
        div.className = `msg ${cls}`;
        div.innerHTML = `<span class="msg-label">${label}</span><span class="msg-text">${text}</span>`;
        transcriptBox.appendChild(div);
    }

    transcriptBox.scrollTop = transcriptBox.scrollHeight;
}

// ─── Status Updates ─────────────────────────────────────────────────────────

function setStatus(status) {
    statusDot.className = 'status-dot ' + status;
    const labels = {
        '': 'Ready',
        'listening': 'Listening...',
        'thinking': 'Thinking...',
        'speaking': 'Agent Speaking',
        'idle': 'Your Turn',
    };
    statusText.textContent = labels[status] || status;
}

// ─── Call Timer ─────────────────────────────────────────────────────────────

function startTimer() {
    callStartTime = Date.now();
    timerInterval = setInterval(() => {
        const elapsed = Math.floor((Date.now() - callStartTime) / 1000);
        const m = String(Math.floor(elapsed / 60)).padStart(2, '0');
        const s = String(elapsed % 60).padStart(2, '0');
        callTimer.textContent = `${m}:${s}`;
    }, 1000);
}

function stopTimer() {
    if (timerInterval) clearInterval(timerInterval);
    timerInterval = null;
}

// ─── Waveform Visualization ─────────────────────────────────────────────────

function startWaveform() {
    if (!analyser) return;
    const bufferLength = analyser.frequencyBinCount;
    const dataArray = new Uint8Array(bufferLength);

    function draw() {
        waveformAnimId = requestAnimationFrame(draw);
        analyser.getByteTimeDomainData(dataArray);

        const w = waveformCanvas.width;
        const h = waveformCanvas.height;
        waveCtx.clearRect(0, 0, w, h);

        // Gradient line
        const gradient = waveCtx.createLinearGradient(0, 0, w, 0);
        gradient.addColorStop(0, '#a855f7');
        gradient.addColorStop(0.5, '#6366f1');
        gradient.addColorStop(1, '#a855f7');

        waveCtx.lineWidth = 2;
        waveCtx.strokeStyle = gradient;
        waveCtx.beginPath();

        const sliceWidth = w / bufferLength;
        let x = 0;
        for (let i = 0; i < bufferLength; i++) {
            const v = dataArray[i] / 128.0;
            const y = (v * h) / 2;
            if (i === 0) waveCtx.moveTo(x, y);
            else waveCtx.lineTo(x, y);
            x += sliceWidth;
        }
        waveCtx.lineTo(w, h / 2);
        waveCtx.stroke();
    }
    draw();
}

function stopWaveform() {
    if (waveformAnimId) cancelAnimationFrame(waveformAnimId);
    waveformAnimId = null;
    const w = waveformCanvas.width;
    const h = waveformCanvas.height;
    waveCtx.clearRect(0, 0, w, h);
    // Draw flat line
    waveCtx.strokeStyle = 'rgba(139, 139, 158, 0.3)';
    waveCtx.lineWidth = 1;
    waveCtx.beginPath();
    waveCtx.moveTo(0, h / 2);
    waveCtx.lineTo(w, h / 2);
    waveCtx.stroke();
}

// ─── PCM Audio Playback ─────────────────────────────────────────────────────

function enqueueAudio(pcmBytes) {
    // pcmBytes is a raw ArrayBuffer of PCM data from Smallest AI
    // Could be Int16 PCM or WAV with header — handle both
    let audioData;
    
    // Check for WAV header (RIFF)
    const view = new DataView(pcmBytes);
    if (pcmBytes.byteLength > 44 &&
        view.getUint32(0, false) === 0x52494646) { // 'RIFF'
        // It's a WAV file — skip the 44-byte header
        audioData = pcmBytes.slice(44);
    } else {
        audioData = pcmBytes;
    }
    
    audioQueue.push(audioData);
    if (!isPlaying) {
        playNextChunk();
    }
}

function playNextChunk() {
    if (audioQueue.length === 0) {
        isPlaying = false;
        // Playback fully finished — unmute mic
        micMuted = false;
        if (endCallPending) {
            endCallPending = false;
            endCall();
        }
        return;
    }
    isPlaying = true;

    if (!playContext) {
        playContext = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: playbackSampleRate });
    }

    const pcmData = audioQueue.shift();
    const int16 = new Int16Array(pcmData);
    const float32 = new Float32Array(int16.length);
    for (let i = 0; i < int16.length; i++) {
        float32[i] = int16[i] / 32768.0;
    }

    const buffer = playContext.createBuffer(1, float32.length, playbackSampleRate);
    buffer.getChannelData(0).set(float32);

    const source = playContext.createBufferSource();
    source.buffer = buffer;
    source.connect(playContext.destination);
    source.onended = () => playNextChunk();
    source.start(0);
}

// ─── WebSocket Call Logic ───────────────────────────────────────────────────

async function startCall() {
    if (isInCall) return;
    clearTranscript();
    audioQueue = [];
    isPlaying = false;
    endCallPending = false;

    ws = new WebSocket(`ws://${window.location.host}/ws/chat?mode=outbound`);
    ws.binaryType = 'arraybuffer';

    ws.onopen = async () => {
        isInCall = true;
        startBtn.disabled = true;
        stopBtn.disabled = false;
        connectionBadge.textContent = 'Live';
        connectionBadge.classList.add('active');
        setStatus('');

        // Send init config
        ws.send(JSON.stringify({
            type: 'start',
            voice_id: voiceSelect.value,
            mode: 'outbound',
            lead_name: 'Abhishek',
        }));

        // Start mic capture
        try {
            micContext = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: 16000 });
            micStream = await navigator.mediaDevices.getUserMedia({
                audio: {
                    echoCancellation: true,
                    noiseSuppression: true,
                    autoGainControl: true,
                }
            });
            const source = micContext.createMediaStreamSource(micStream);

            // Analyser for waveform
            analyser = micContext.createAnalyser();
            analyser.fftSize = 256;
            source.connect(analyser);

            // AudioWorklet for capture
            await micContext.audioWorklet.addModule('audio-processor.js');
            workletNode = new AudioWorkletNode(micContext, 'audio-recorder-processor');
            workletNode.port.onmessage = (e) => {
                if (ws && ws.readyState === WebSocket.OPEN && !micMuted) {
                    ws.send(e.data);
                }
            };
            source.connect(workletNode);

            startTimer();
            startWaveform();
            setStatus('listening');
        } catch (e) {
            console.error('Microphone error:', e);
            setStatus('');
            addMessage('agent', 'Could not access microphone. Please check permissions.');
        }
    };

    ws.onmessage = (event) => {
        if (event.data instanceof ArrayBuffer) {
            // Binary frame = raw PCM audio from TTS — mute mic to avoid echo
            micMuted = true;
            enqueueAudio(event.data);
            return;
        }

        // JSON control message
        try {
            const msg = JSON.parse(event.data);
            switch (msg.type) {
                case 'interim_text':
                    addMessage('customer', msg.text, true);
                    break;
                case 'customer_text':
                    addMessage('customer', msg.text);
                    break;
                case 'agent_text':
                    addMessage('agent', msg.text);
                    break;
                case 'audio_end':
                    // TTS finished — unmute mic once playback drains
                    if (!isPlaying) micMuted = false;
                    break;
                case 'status':
                    setStatus(msg.status);
                    if (msg.status === 'listening') micMuted = false;
                    break;
                case 'end_call':
                    endCallPending = true;
                    if (!isPlaying && audioQueue.length === 0) {
                        endCallPending = false;
                        endCall();
                    }
                    break;
                default:
                    break;
            }
        } catch (e) {
            console.warn('Unparseable WS message:', event.data);
        }
    };

    ws.onerror = (e) => {
        console.error('WebSocket error:', e);
    };

    ws.onclose = () => {
        endCall();
    };
}

function endCall() {
    isInCall = false;
    startBtn.disabled = false;
    stopBtn.disabled = true;
    connectionBadge.textContent = 'Offline';
    connectionBadge.classList.remove('active');
    setStatus('');
    stopTimer();
    stopWaveform();

    // Stop mic
    if (workletNode) { workletNode.disconnect(); workletNode = null; }
    if (micStream) { micStream.getTracks().forEach(t => t.stop()); micStream = null; }
    if (micContext) { micContext.close(); micContext = null; }
    analyser = null;

    // Close playback
    if (playContext) { playContext.close(); playContext = null; }

    if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: 'end_call' }));
        ws.close();
    }
    ws = null;
}

// ─── Event Listeners ────────────────────────────────────────────────────────

startBtn.addEventListener('click', startCall);
stopBtn.addEventListener('click', endCall);

// ─── Init ───────────────────────────────────────────────────────────────────

window.addEventListener('load', () => {
    loadVoices();
    stopWaveform();  // Draw initial flat line
});
