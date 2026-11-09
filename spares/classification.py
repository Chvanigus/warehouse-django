"""Осторожная классификация номенклатуры: только явные признаки в названии."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
import re
import unicodedata


CLASSIFIER_VERSION = 'rules-v1'
CATEGORY_NAMES = {
    'unknown': 'Не определено', 'filters': 'Фильтры', 'engine': 'Двигатель',
    'fuel': 'Топливная система', 'cooling': 'Система охлаждения', 'lubrication': 'Система смазки',
    'transmission': 'Трансмиссия', 'brakes': 'Тормозная система',
    'suspension': 'Подвеска и ходовая часть', 'steering': 'Рулевое управление',
    'electrical': 'Электрооборудование и освещение', 'body': 'Кабина, кузов и оснащение',
    'wheels': 'Колёса и шины', 'hydraulics': 'Гидравлика', 'pneumatics': 'Пневматика',
    'fasteners': 'Крепёж', 'seals_bearings': 'Подшипники и уплотнения',
    'belts_hoses': 'Ремни, рукава и шланги', 'fluids': 'Масла, жидкости и смазки',
    'tools': 'Инструмент и оборудование', 'consumables': 'Расходные материалы',
    'agricultural': 'Сельхозтехника и рабочие органы', 'mechanical': 'Механические детали и привод',
    'fittings': 'Соединения и фитинги',
}

# Сначала тип самой детали: «болт топливного насоса» остаётся крепежом.
TYPE_RULES = (
    ('body', r'^ремень\s+безопасност\w*\b'),
    ('electrical', r'^(?:рукав|трубка)\s+термоусадоч\w*\b'),
    ('fasteners', r'^(?:комплект\s+)?(?:болт(?:ы|а|ов|ик\w*)?|гайк(?:а|и|е|у|ой|ами|ах|ам)|шайб\w*|шпильк\w*|саморез\w*|винт(?:ы|а|ов|ик\w*)?|заклепк\w*|шплинт\w*|хомут\w*|гровер\w*|кольцо стопорн\w*)\b'),
    ('seals_bearings', r'^(?:(?:комплект|набор)\s+)?(?:подшипник|сальник|манжет|прокладк|уплотнен|уплотнител|кольцо уплотн|пыльник)\w*\b'),
    ('filters', r'^(?:элемент\s+)?(?:фильтр|фильтроэлемент)\w*\b|^ф\s*/\s*(?:возд|масл|топл|гидр|груб|тонк|салон)\w*\b'),
    ('belts_hoses', r'^(?:комплект\s+)?(?:ремень|ремни|рукав|шланг|патрубок|рвд)\w*\b'),
    ('fittings', r'^(?:штуцер|фитинг|тройник|быстросъем|б\s*/\s*р\s*с)\w*\b'),
)

# Разные явные системы в одном названии требуют ручного решения.
SYSTEM_RULES = (
    ('filters', r'\b(?:фильтрующ\w* элемент|элемент фильтр\w*|фильтроэлемент)\b'),
    ('engine', r'\b(?:двигател\w*|дизель|гбц|порш\w*|коленвал\w*|коленчат\w* вал|распредвал\w*|распределительн\w* вал|шатун\w*|гильз\w* цилиндр\w*|вкладыш\w*|маховик\w*|турбокомпрессор\w*|турбин\w*|клапан\w* впуск\w*|клапан\w* выпуск\w*|глушител\w*|выхлоп\w*|свеч\w* накал\w*|свеч\w* зажиган\w*)\b'),
    ('fuel', r'\b(?:топлив\w*|тнвд|тннд|форсунк\w*|бензонасос\w*|бензобак\w*|карбюратор\w*|сепаратор\w* топлива)\b'),
    ('cooling', r'\b(?:радиатор\w*|термостат\w*|помпа\w*|водяно\w* насос\w*|насос\w* водян\w*|вентилятор\w*|охлажден\w*|расширительн\w* бачок\w*|вискомуфт\w*)\b'),
    ('lubrication', r'\b(?:маслонасос\w*|масляны\w* насос\w*|насос\w* масляны\w*|маслоприемник\w*|маслоохладител\w*|масляны\w* радиатор\w*|тавотниц\w*|масленк\w*|трубк\w*\b.{0,35}\bсмазк\w*)\b'),
    ('transmission', r'\b(?:сцепл\w*|кпп|акпп|мкпп|коробк\w* передач|кардан\w*|крестовин\w*|полуос\w*|дифференциал\w*|редуктор\w*|шрус\w*|синхронизатор\w*|раздат\w*)\b'),
    ('brakes', r'\b(?:торм\w*|суппорт\w*|абс|abs|энергоаккумулятор\w*|трещотк\w* торм\w*)\b'),
    ('suspension', r'\b(?:рессор\w*|амортизатор\w*|стабилизатор\w*|сайлен[т]?[ -]?блок\w*|шквор\w*|ступиц\w*|балансир\w*|реактивн\w* тяг\w*|тяг\w* реактивн\w*|пневморессор\w*|пневмоподушк\w*)\b'),
    ('steering', r'\b(?:рулев\w*|рул\w* тяг\w*|гур|гидроусилител\w*|наконечник\w* рул\w*)\b'),
    ('electrical', r'\b(?:генератор\w*|стартер\w*|аккумулятор\w*|акб|провод\w*|кабел\w*|электричес\w*|электрон\w*|электро(?:двигател|мотор|муфт|провод|магнит|клапан|насос|вентилятор|стартер|оборудован|стекло|нагреват)\w*|ламп\w*|фар\w*|фонар\w*|реле|предохранител\w*|розетк\w*|разъем\w*|разьем\w*|выключател\w*|переключател\w*|сигнал\w*|датчик\w*|спидометр\w*|тахограф\w*)\b'),
    ('body', r'\b(?:кабин\w*|кузов\w*|бампер\w*|брызговик\w*|капот\w*|крыло|крылья|двер\w*|стекл\w*|зеркал\w*|сиден\w*|сидушк\w*|дворник\w*|щетк\w* стекло\w*|стеклоочистител\w*|замок\w*|ручк\w* двер\w*|ремень безопасн\w*|кондиционер\w*|омывател\w*)\b'),
    ('wheels', r'\b(?:автошин\w*|сельхозшин\w*|шин[аы]\s+\d\w*|шин\w*\s+(?:автомоб\w*|грузов\w*)|покрышк\w*|автокамер\w*|камера\s+(?:\d+[.,/]\d+|колес\w*)|диск\w* колес\w*|колес\w* диск\w*|вентиль\w* камер\w*)\b'),
    ('hydraulics', r'\b(?:гидроцилиндр\w*|г/цилиндр\w*|гидронасос\w*|гидромотор\w*|гидрораспределител\w*|гидравл\w*|насос\w* нш|нш[ -]?\d+)\b'),
    ('pneumatics', r'\b(?:компрессор\w*|пневмокран\w*|пневмоклапан\w*|пневмофитинг\w*|осушител\w* воздуха|влагоотделител\w*|ресивер\w*)\b'),
    ('fluids', r'^(?:масло|смазка|антифриз|тосол|жидкость|литол|солидол|adblue)\b'),
    ('tools', r'\b(?:гаечны\w* ключ\w*|ключ\w*\s+(?:гаечн|бал+он|бол+он|трещ|т+ещ|четырех|шестигран|разводн|накидн|рожков)\w*|набор\b.{0,25}\b(?:ключ|голов|сверл|инструмент|бит)\w*|головк\w*\s+(?:торцев|под вороток)\w*|домкрат\w*|съемник\w*|отвертк\w*|пассатиж\w*|плоскогубц\w*|молоток\w*|дрел\w*|сверл\w*|шлифмашин\w*|болгарк\w*|гайковерт\w*|болторез\w*|метчик\w*|плашк\w*|зубил\w*|керн\w*|долото плоск\w*)\b'),
    ('consumables', r'\b(?:герметик\w*|клей|изолент\w*|ветош\w*|перчатк\w*|электрод\w*|наждач\w*|шкурк\w*|краск\w*|эмаль\w*|растворител\w*|(?:диск|круг)\w*\s+(?:отрезн|шлифов|зачистн)\w*)\b'),
    ('agricultural', r'\b(?:жатк\w*|шнек\w*|битер\w*|граблин\w*|лемех\w*|сошник\w*|борон\w*|культиватор\w*|сеялк\w*|молотил\w*|соломотряс\w*|зернов\w*|колосов\w*|транспортер\w*|наральник\w*|плуг\w*|чизел\w*|высев\w*|пропашн\w*|лапа\s+(?:ксп|кпм|скп)|долото\s+(?:кпш|кпг))\b'),
)

MECHANICAL_PART = re.compile(
    r'^(?:втулк\w*|палец|пальц\w*|звездочк\w*|вал|валы|шкив\w*|ось|оси|рычаг\w*|'
    r'шестерн\w*|шестерен\w*|цепь|цепи|звено|звень\w*|муфт\w*|ролик\w*|пружин\w*|'
    r'трос\w*|шарнир\w*|корпус подшипник\w*)\b'
)


@dataclass(frozen=True)
class Classification:
    """Результат правила с объяснением и обязательной проверкой автоклассификации."""

    code: str
    confidence: Decimal
    reason: str
    needs_review: bool = True


def normalize_name(value):
    """Свести регистр и пробелы, сохранив числа и знаки артикула для анализа дублей."""
    value = unicodedata.normalize('NFKC', value or '').casefold().replace('ё', 'е')
    return ' '.join(value.split())


def classify_name(name):
    """Выдать категорию только при явном единственном признаке; прочее оставить неизвестным."""
    normalized = normalize_name(name)
    # В части справочника артикул стоит перед названием, например «3804304 САЛЬНИК ...».
    # Убираем его только для определения типа; исходное имя и сравнение дублей сохраняются.
    part_name = re.sub(r'^\d[\w./*()–-]*\s+', '', normalized, count=1)
    for code, pattern in TYPE_RULES:
        if re.search(pattern, part_name):
            return Classification(code, Decimal('0.95'), f'{CLASSIFIER_VERSION}:type:{code}')
    matches = {code for code, pattern in SYSTEM_RULES if re.search(pattern, normalized)}
    # Масляный радиатор имеет явное назначение в системе смазки.
    if matches == {'cooling', 'lubrication'}:
        matches = {'lubrication'}
    if len(matches) == 1:
        code = matches.pop()
        return Classification(code, Decimal('0.90'), f'{CLASSIFIER_VERSION}:system:{code}')
    if not matches and MECHANICAL_PART.search(part_name):
        return Classification('mechanical', Decimal('0.85'), f'{CLASSIFIER_VERSION}:type:mechanical')
    reason = 'ambiguous:' + ','.join(sorted(matches)) if matches else 'no-explicit-match'
    return Classification('unknown', Decimal('0.00'), f'{CLASSIFIER_VERSION}:{reason}'[:100])


def classify_records(records):
    """Классифицировать экспорт без доступа к базе и собрать счётчики категорий."""
    rows = []
    counts = Counter()
    for record in records:
        result = classify_name(record['name'])
        counts[result.code] += 1
        rows.append({
            'id': record.get('id', record.get('pk')), 'name': record['name'], 'sku': record.get('sku'),
            'category_code': result.code, 'category': CATEGORY_NAMES[result.code],
            'confidence': str(result.confidence), 'needs_review': result.needs_review, 'reason': result.reason,
        })
    return rows, dict(sorted(counts.items()))


def find_name_duplicates(records):
    """Выделить кандидатов по точному и нормализованному имени, ничего не объединяя."""
    exact, normalized = defaultdict(list), defaultdict(list)
    for record in records:
        item = {'id': record.get('id', record.get('pk')), 'name': record['name'], 'sku': record.get('sku')}
        exact[record['name']].append(item)
        normalized[normalize_name(record['name'])].append(item)
    return {
        'exact_name': [{'name': key, 'items': items} for key, items in sorted(exact.items()) if len(items) > 1],
        'normalized_name': [
            {'name': key, 'items': items} for key, items in sorted(normalized.items()) if len(items) > 1
        ],
    }
