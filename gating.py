"""Чистая логика решения статуса прогона — БЕЗ сети, БЕЗ БД. Тестируемо изолированно.

Гейт живёт в скрейпере (вызывается из его пути записи runs), а ЭТА функция — его
чистое ядро. Поведение гейта не меняется:
  - ok       только если собрано >= floor И хотя бы одна деталь распарсилась;
  - degraded если собрали что-то (>0), но ниже порога или ни одной валидной детали;
  - fail     если 0 записей (в т.ч. жёсткий провал list с http_error).
"""


def decide_run_status(collected, floor, detail_parsed, http_error):
    """collected:int, floor:int, detail_parsed:bool, http_error:str|None
    -> 'ok' | 'degraded' | 'fail'
    """
    if collected >= floor and detail_parsed:
        return "ok"
    if collected > 0:
        return "degraded"
    return "fail"
