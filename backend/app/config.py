from pydantic import SecretStr
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # SecretStr keeps credentials out of reprs, logs and tracebacks.
    database_url: SecretStr
    hmac_secret: SecretStr


settings = Settings()
