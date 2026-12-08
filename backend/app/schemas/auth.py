from __future__ import annotations

from datetime import date

from pydantic import BaseModel, EmailStr, Field


class RegisterIn(BaseModel):
    user_id: str = Field(min_length=3, max_length=40)
    full_name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)
    confirm_password: str = Field(min_length=1, max_length=128)
    date_of_birth: date


class LoginIn(BaseModel):
    identifier: str = Field(min_length=1, max_length=254, description="User ID or any email on the account")
    password: str = Field(min_length=1, max_length=128)
    remember_me: bool = False


class GoogleLoginIn(BaseModel):
    credential: str = Field(min_length=20, max_length=4096, description="Google ID token from Google Identity Services")
    remember_me: bool = False


class ChangePasswordIn(BaseModel):
    current_password: str = Field(default="", max_length=128)
    new_password: str = Field(min_length=1, max_length=128)
    confirm_password: str = Field(min_length=1, max_length=128)


class ForgotPasswordIn(BaseModel):
    identifier: str = Field(min_length=1, max_length=254)


class ResetPasswordIn(BaseModel):
    identifier: str = Field(min_length=1, max_length=254)
    code: str = Field(min_length=4, max_length=40)
    new_password: str = Field(min_length=1, max_length=128)
    confirm_password: str = Field(min_length=1, max_length=128)


class ProfileUpdateIn(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    phone: str | None = Field(default=None, max_length=25)
    # WhatsApp: same as the phone number (true), or a different number given in ``whatsapp`` (false).
    whatsapp_same_as_phone: bool | None = None
    whatsapp: str | None = Field(default=None, max_length=25)
    date_of_birth: date | None = None
