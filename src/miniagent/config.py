import os
import re

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Config(BaseModel):
    """Environment overrides use MINI_ plus the uppercase field name."""

    model_config = ConfigDict(frozen=True, allow_inf_nan=False)
    steps: int = Field(8, ge=1, le=50)
    limit: int = Field(12, ge=1, le=64)
    timeout: float = Field(60, gt=0)
    model_timeout: float = Field(20, gt=0)
    retries: int = Field(2, ge=0, le=5)
    window: int = Field(8192, gt=0)
    output: int = Field(1024, gt=0)
    reserve: int = Field(512, ge=0)
    trigger: float = Field(0.85, gt=0.7, le=1)
    recent: int = Field(6, ge=1)
    result_bytes: int = Field(1800, ge=500)
    summary: bool = True
    poll_ms: int = Field(350, ge=100, le=5000)

    @property
    def budget(self):
        return self.window - self.output - self.reserve

    @model_validator(mode="after")
    def validate_budget(self):
        if self.budget < 512:
            raise ValueError("input budget must be >=512")
        return self

    @classmethod
    def load(cls):
        return cls(
            **{
                k: os.environ["MINI_" + k.upper()]
                for k in cls.model_fields
                if "MINI_" + k.upper() in os.environ
            }
        )


def estimate(text):
    """Approximation only. Count CJK, punctuation, ASCII runs and emoji separately."""
    return sum(
        (len(t) + 2) // 3
        if t.isascii() and t.isalnum()
        else 2
        if ord(t[0]) > 65535
        else 1
        for t in re.findall(r"[a-zA-Z0-9]+|[^a-zA-Z0-9]", text)
    )
