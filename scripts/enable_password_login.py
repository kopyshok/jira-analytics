"""Аварийно вернуть вход по паролю администраторам, если корпоративный вход
(Keycloak) сломался, а вход по паролю отключён в «Настройки → Корпоративный вход».

Запуск на сервере (из папки сервиса или в контейнере):
    python scripts/enable_password_login.py
"""
import sys

sys.path.insert(0, ".")

from app.database import SessionLocal  # noqa: E402
from app.models.app_setting import AppSetting  # noqa: E402
from app.services.sso import KEY_PASSWORD_OFF  # noqa: E402


def main() -> None:
    db = SessionLocal()
    try:
        row = db.query(AppSetting).filter(AppSetting.key == KEY_PASSWORD_OFF).first()
        if row is not None:
            row.value = "false"
            db.commit()
        print("Готово: администраторы снова могут войти по паролю.")
    finally:
        db.close()


if __name__ == "__main__":
    main()
