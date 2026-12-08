Place one-shot trigger audio files (.ogg, .mp3, or .wav) in:
- positive/  -> randomly selected when POST /triggers sends {"polarity": "positive", ...}
- negative/  -> randomly selected when POST /triggers sends {"polarity": "negative", ...}

Files placed directly in triggers/ can still be invoked by exact stem via sound_id, e.g.:
- thunderclap.ogg -> {"sound_id": "thunderclap", ...}

sound-player scans these directories once at startup.
