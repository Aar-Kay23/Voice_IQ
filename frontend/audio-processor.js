/**
 * AudioWorklet processor for real-time microphone capture.
 * 
 * Captures audio at the browser's native sample rate (usually 48kHz),
 * downsamples to 16kHz for Deepgram, and sends Int16 PCM chunks.
 */
class AudioRecorderProcessor extends AudioWorkletProcessor {
    constructor() {
        super();
        this.bufferSize = 2048;  // ~42ms at 48kHz
        this.buffer = new Float32Array(this.bufferSize);
        this.bytesWritten = 0;
    }

    process(inputs, outputs, parameters) {
        const input = inputs[0];
        if (input.length > 0) {
            const channelData = input[0];
            for (let i = 0; i < channelData.length; i++) {
                this.buffer[this.bytesWritten++] = channelData[i];
                if (this.bytesWritten >= this.bufferSize) {
                    this.flush();
                }
            }
        }
        return true;
    }

    flush() {
        // Downsample from native rate (48kHz) to 16kHz (ratio = 3)
        // Simple decimation — acceptable for speech
        const ratio = Math.round(sampleRate / 16000);
        const downsampledLength = Math.floor(this.bufferSize / ratio);
        const int16 = new Int16Array(downsampledLength);

        for (let i = 0; i < downsampledLength; i++) {
            let s = Math.max(-1, Math.min(1, this.buffer[i * ratio]));
            int16[i] = s < 0 ? s * 0x8000 : s * 0x7FFF;
        }

        this.port.postMessage(int16.buffer, [int16.buffer]);
        this.bytesWritten = 0;
        this.buffer = new Float32Array(this.bufferSize);
    }
}

registerProcessor('audio-recorder-processor', AudioRecorderProcessor);
