"""Тонкий шим: схема и доступ к БД теперь живут в storage.py (шов хранилища).

Оставлен для обратной совместимости `python3 db.py` (применить схему). Скрейпер,
report, view, liveness НЕ импортируют этот модуль — они ходят через storage.py.
"""
import storage


def init(db_path=None):
    # db_path игнорируется: путь/бэкенд берёт config через storage
    storage.init()


if __name__ == "__main__":
    storage.init()
    import config
    print(f"schema applied → backend={storage.backend_name()} ({config.DB_PATH})")
