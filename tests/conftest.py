import os
os.environ.setdefault("SUBMIT_MIN_INTERVAL_S", "0")      # the 5 s burst limit has its own tests; the rest submit rapidly
os.environ.setdefault("CHAOSSHIELD", "1")              # off by default; tests/test_shield_switch.py covers it off
os.environ.setdefault("SHIELD_WORKER_MODE", "off")
os.environ.setdefault("AUTO_START_QUEUE", "0")        # most tests drive Next by hand; auto-start has its own tests
os.environ.setdefault("SHIELD_ENFORCE", "0")           # legacy queue tests use links; shield tests turn it on
os.environ.setdefault("SHIELD_PLAYER_TOKEN", "pk-test")
os.environ.setdefault("SHIELD_API_TOKEN", "api-test")
os.environ.setdefault("SHIELD_VIDEO_PLAYBACK_ENABLED", "0")
os.environ.setdefault("GUEST_SIGNUP_PROMPT", "0")     # most tests submit as guests directly; tests/test_drafts.py turns it on
