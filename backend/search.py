"""Recognizable Russian names alongside the inventory's English/Korean names."""
import re
import unicodedata

import i18n_ru


ALIASES = [
    ('киа', 'кия', 'kia', '기아'),
    ('хендай', 'хёндай', 'хундай', 'хюндай', 'hyundai', '현대'),
    ('порше', 'порш', 'porsche', '포르쉐'),
    ('бмв', 'бэ-эм-вэ', 'bmw'),
    ('мерседес', 'бенц', 'mercedes', 'benz', '벤츠'),
    ('дженезис', 'генезис', 'genesis', '제네시스'),
    ('ауди', 'audi', '아우디'), ('вольво', 'volvo', '볼보'),
    ('тесла', 'tesla', '테슬라'), ('тойота', 'toyota', '토요타'),
    ('лексус', 'lexus', '렉서스'), ('ниссан', 'nissan', '닛산'),
    ('хонда', 'honda', '혼다'), ('мазда', 'mazda', '마쯔다'),
    ('шевроле', 'chevrolet', '쉐보레'), ('форд', 'ford', '포드'),
    ('фольксваген', 'фольцваген', 'volkswagen', '폭스바겐'),
    ('рено', 'renault', '르노'), ('мини', 'mini', '미니'),
    ('сангйонг', 'санг йонг', 'ссангйонг', 'ssangyong', '쌍용'),
    ('лендровер', 'ленд', 'ровер', 'land', 'rover', '랜드로버'),
    ('джип', 'jeep', '지프'), ('пежо', 'peugeot', '푸조'),
    ('кайен', 'кайенн', 'кайенне', 'каен', 'cayenne', '카이엔'),
    ('макан', 'macan', '마칸'), ('панамера', 'panamera', '파나메라'),
    ('тайкан', 'taycan', '타이칸'),
    ('спортейдж', 'спортаж', 'sportage', '스포티지'),
    ('соренто', 'ссоренто', 'sorento', '쏘렌토'),
    ('оптима', 'optima', 'k5', '케이5'), ('селтос', 'seltos', '셀토스'),
    ('мохаве', 'mohave', '모하비'), ('карнивал', 'carnival', '카니발'),
    ('ниро', 'niro', '니로'), ('стингер', 'stinger', '스팅어'),
    ('рио', 'rio', '리오'), ('сид', 'ceed', '씨드'),
    ('тукссон', 'туссан', 'туcсан', 'tucson', '투싼'),
    ('сантафе', 'санта', 'santa', '싼타페'),
    ('палисад', 'палисейд', 'palisade', '팰리세이드'),
    ('соната', 'sonata', '쏘나타'), ('аванта', 'аванте', 'avante', '아반떼', 'elantra', 'элантра'),
    ('грандер', 'грандеур', 'grandeur', '그랜저'),
    ('старекс', 'starex', '스타렉스'), ('стария', 'staria', '스타리아'),
    ('кона', 'kona', '코나'), ('ионик', 'ioniq', '아이오닉'),
    ('камри', 'camry', '캠리'), ('королла', 'corolla', '코롤라'),
    ('альтима', 'altima', '알티마'), ('каптива', 'captiva', '캡티바'),
    ('рекстон', 'rexton', '렉스턴'), ('купер', 'cooper', '쿠퍼'),
    ('модель', 'model', '모델'), ('класс', 'class', '클래스'),
]


def normalize(value):
    return unicodedata.normalize('NFKC', value).casefold().replace('ё', 'е')


GROUPS = [tuple(dict.fromkeys(normalize(value) for value in group)) for group in ALIASES]
GROUPS += [(normalize(korean), normalize(english)) for korean, english in i18n_ru.BRAND_MAP.items()]
TRANSLITERATION = dict(zip('абвгдежзийклмнопрстуфхцчшщъыьэюя',
                          ('a','b','v','g','d','e','zh','z','i','y','k','l','m','n','o','p','r','s','t','u','f','kh','ts','ch','sh','shch','','y','','e','yu','ya')))


def search_terms(query):
    """AND words, OR aliases for each word; never interpolate input into SQL."""
    result, seen = [], set()
    for token in re.findall(r'[^\W_]+(?:-[^\W_]+)*', normalize(query)):
        variants = {token}
        for group in GROUPS:
            if token in group or (len(token) >= 2 and re.search('[а-я]', token)
                                 and any(alias.startswith(token) for alias in group)):
                variants.update(group)
        if re.search('[а-я]', token):
            variants.add(''.join(TRANSLITERATION.get(char, char) for char in token))
        if re.fullmatch('х[1-9]', token):
            variants.add('x' + token[1:])
        key = tuple(sorted(value for value in variants if value))
        if key not in seen:
            result.append(key); seen.add(key)
    return result
