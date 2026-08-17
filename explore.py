import sys
try:
    import pocket_tts
    from pocket_tts import TTSModel
    print("Pocket TTS TTSModel signature/help:")
    import inspect
    print(inspect.signature(TTSModel.generate))
    print(inspect.getdoc(TTSModel.generate))
except Exception as e:
    print(f"Error loading pocket_tts: {e}")

print("="*40)

try:
    import moshi
    print("Moshi modules:")
    for name in dir(moshi):
        print(" -", name)
except Exception as e:
    print(f"Error loading moshi: {e}")
