from functools import lru_cache
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    jarvis_uid: str = ""
    timezone: str = "Asia/Kolkata"

    firebase_service_account_json: str = ""
    google_application_credentials: str = ""

    cors_origins: str = "http://localhost:3000"
    cron_secret: str = ""

    llm_provider: str = "gemini"
    llm_model: str = ""
    anthropic_api_key: str = ""
    gemini_api_key: str = ""

    tomtom_api_key: str = ""

    email_address: str = ""
    email_app_password: str = ""      # SMTP/IMAP; used when the Gmail API isn't set up
    # Gmail API (HTTPS): needed where email ports are blocked, e.g. Render's free plan
    gmail_client_id: str = ""
    gmail_client_secret: str = ""
    gmail_refresh_token: str = ""
    sender_name: str = "Presqio Team"
    daily_email_cap: int = 50        # hard limit per day, protects the Gmail account

    # automatic sending (cron every 30 min); "pause auto" on Telegram turns it off
    auto_send_per_run: int = 5
    auto_send_from: str = "10:00"    # local time, Monday–Saturday
    auto_send_until: str = "14:00"
    auto_daily_cap: int = 40         # automatic batches stop here; manual "send" can use the rest

    # daily caps on Gemini, kept well under the free allowance (see services/usage.py)
    voice_calls_per_day: int = 10
    voice_minutes_per_call: int = 10
    ai_requests_per_day: int = 500   # chat, sorting replies, transcribing voice notes
    tts_per_day: int = 10            # spoken replies (the voice note in the daily report)

    # the night explorer (cron 12:30–5 AM IST): areas searched per night
    explore_areas_per_night: int = 6


    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_webhook_secret: str = ""
    telegram_mode: str = "polling"   # "polling" for local dev, "webhook" when deployed
    # locally, polling would delete the deployed bot's webhook (Telegram allows one or the other), and the
    # deployed bot then hears nothing. Polling only takes over when this is true.
    telegram_take_over: bool = False

    # Render sets this to the service's public URL (https://<name>.onrender.com)
    render_external_url: str = ""

    # Booking engine: Orion's booking API (app/booking/)
    orion_api_url: str = ""              # e.g. https://dev.orion.bernailab.com/api
    agent_booking_api_token: str = ""    # sent as x-agent-api-key; the depot comes from Orion's operational settings
    pricing_service_url: str = ""        # the fare calculator, e.g. http://host:8000/api/pricing/calculate
    pricing_service_api_key: str = ""    # sent as x-api-key
    # the public booking page (/book, no login): calls a day across everyone, and per device per hour
    public_booking_calls_per_day: int = 100
    public_booking_calls_per_hour: int = 6
    # recognise /book callers by the number they say (name, saved addresses). On for testing; turn OFF before
    # real customers use the page: anyone could say someone else's number and hear their details
    public_booking_recognise: bool = True
    booking_require_fare: bool = False   # on: nothing is booked without Orion's fare (needs pricing access)
    booking_timezone: str = "Europe/London"
    booking_voice: str = "Aoede"           # the receptionist's voice on booking calls (a Gemini Live voice)
    google_maps_server_api_key: str = ""   # Geocoding API + Routes API; without it, OpenStreetMap

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
