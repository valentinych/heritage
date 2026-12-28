"""Build the Belarusian data of the /mk section from the per-settlement workbook.

    python3 -I build_mk.py SHEET.xlsx OUT_DIR

Translation files are read from the directory of this script.
Links to Google Docs and Drive are never copied: the site is public.
"""
import difflib
import json
import re
import shutil
import sys
import unicodedata
from pathlib import Path

import openpyxl

HERE = Path(__file__).resolve().parent
CYR = re.compile('[А-Яа-яЁёІіЎў]')
RU_ONLY = re.compile('[ИиЩщЪъ]')
SEP = re.compile(r'(\n+|\s*[;·•→↗|]\s*|:\s+|\.\s+|,\s+|\s+[—–]\s+|\s*[\[\]«»"“”]\s*|\s+[=+×]\s+|[?!]\s+)')
LAT = re.compile(r'[A-Za-zÀ-ɏ][A-Za-zÀ-ɏ\'’\-]*(?:[ .]+[A-Za-zÀ-ɏ][A-Za-zÀ-ɏ\'’\-]*)*')
NUM = re.compile(r'\d+(?:[.\-–/]\d+)*')
FAMILY_ID = re.compile(r'\b(?:NM|DU|DK|KR|ST|P)\d{3,4}\b')
HYPERLINK = re.compile(r'^=HYPERLINK\("((?:[^"]|"")*)"\s*[,;]\s*"((?:[^"]|"")*)"\)$', re.I)
# The author's research marks about their own tree stay in the workbook only.
MARKS = re.compile(r'★ (?:фамилия из вашего дерева|Фамилия из списка для проверки)(?:;[ \t]*|\n)?')
PRIVATE_HOSTS = ('docs.google.', 'drive.google.')
BOOK_HEADING = re.compile(r'^(НОВАЯ МЫШЬ|ПОЛОНКА|СТОЛОВИЧИ|ДАРЕВО|КРОШИН)\s+·')
BOOKS = ['Новая Мышь', 'Полонка', 'Столовичи', 'Дарево', 'Крошин']
BOOKS_BE = ['Новая Мыш', 'Палонка', 'Сталовічы', 'Дарава', 'Крошын']
STATUS = {
    'Вероятно': 'Верагодна', 'В составе города': 'У складзе горада', 'Не установлено': 'Не ўстаноўлена',
    'Уточнено': 'Удакладнена', 'Переименовано': 'Перайменавана', 'Историческое имя': 'Гістарычнае імя',
    'Два кандидата': 'Два кандыдаты', 'Урочище': 'Урочышча',
}
TYPES = {
    'Тип не указан': '', 'Деревня': 'вёска', 'Владение (Pradio)': 'уладанне (Pradio)', 'Застенок': 'засценак',
    'Двор': 'двор', 'Имение': 'маёнтак', 'Фольварк': 'фальварак', 'Монастырь': 'манастыр', 'Мельницы': 'млыны',
    'Околица': 'аколіца', 'Усадьба': 'сядзіба', 'Почта': 'пошта', 'Город': 'горад', 'Владение': 'уладанне',
    'Корчма': 'карчма', 'Мельница': 'млын', 'Местечко': 'мястэчка', 'Плебания': 'плябанія',
    'Лесной дом': 'лясны дом', 'Владение (Possesione)': 'уладанне (Possesione)', 'Село': 'сяло',
    'Замок': 'замак', 'Урочище': 'урочышча',
}


def numbered(path):
    out = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        if '\t' in line:
            number, text = line.split('\t', 1)
            out[int(number)] = text
    return out


def pairs(source, *targets):
    ru = numbered(HERE / source)
    be = {}
    for name in targets:
        be.update(numbered(HERE / name))
    return {text: be[number] for number, text in ru.items() if number in be}


FRAGMENTS = pairs('keys.txt', 'tr1.tsv', 'tr2.tsv', 'tr3.tsv', 'tr4.tsv')
NOTES = pairs('expl.txt', 'expl1.tsv', 'expl2.tsv', 'expl3.tsv')
LABELS = pairs('labels.txt', 'labels.tsv')
NAMES = dict(line.split('\t') for line in (HERE / 'names.tsv').read_text(encoding='utf-8').splitlines() if line)
OSM = json.loads((HERE / 'nomi.json').read_text(encoding='utf-8'))

missing = {}


def fill(template, latin, numbers):
    latin, numbers = iter(latin), iter(numbers)
    out = []
    for char in template:
        if char == '@':
            out.append(next(latin, '@'))
        elif char == '#':
            out.append(next(numbers, '#'))
        else:
            out.append(char)
    return ''.join(out)


def fragment(part):
    if not CYR.search(part):
        return part
    core = part.strip()
    latin = LAT.findall(core)
    masked = LAT.sub('@', core)
    numbers = NUM.findall(masked)
    key = NUM.sub('#', masked)
    template = FRAGMENTS.get(key)
    if template is None:
        missing[key] = missing.get(key, 0) + 1
        return part
    if template.count('@') != key.count('@') or template.count('#') != key.count('#'):
        raise SystemExit(f'placeholders differ: {key!r} -> {template!r}')
    lead = part[:len(part) - len(part.lstrip())]
    tail = part[len(part.rstrip()):]
    return lead + fill(template, latin, numbers) + tail


def tr(text):
    return ''.join(fragment(part) for part in SEP.split(text))


def label(text):
    key = NUM.sub('#', text)
    if not CYR.search(text):
        return text
    if key in LABELS:
        return fill(LABELS[key], [], NUM.findall(text))
    missing['LABEL ' + key] = 1
    return text


def place_name(part):
    if part in NAMES:
        return NAMES[part]
    if not CYR.search(part):
        return part
    if OSM.get(part):
        return OSM[part][0]
    missing['NAME ' + part] = 1
    return part


def modern(text):
    if not text:
        return ''
    if text in NAMES:
        return NAMES[text]
    out = []
    for piece in re.split(r'(\s+или\s+|;\s*)', text):
        if re.fullmatch(r'\s+или\s+', piece):
            out.append(' або ')
        elif re.fullmatch(r';\s*', piece):
            out.append('; ')
        else:
            out.append(place_name(piece.strip()))
    return ''.join(out)


def slugify(text):
    text = text.replace('ł', 'l').replace('Ł', 'L')
    text = unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode()
    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')


def public_url(url):
    if not url or not url.startswith(('http://', 'https://')):
        return None
    host = url.split('/', 3)[2].lower()
    return None if host.startswith(PRIVATE_HOSTS) else url


def segments(text, families, here):
    """Split text into [text, href] pieces, linking family numbers."""
    out, last = [], 0
    for match in FAMILY_ID.finditer(text):
        slug = families.get(match.group())
        if slug is None:
            continue
        if match.start() > last:
            out.append([text[last:match.start()], None])
        anchor = '#' + match.group()
        out.append([match.group(), anchor if slug == here else f'/mk/{slug}{anchor}'])
        last = match.end()
    if last < len(text):
        out.append([text[last:], None])
    return out


def cell_value(cell):
    """Return (text, url) of a source cell."""
    value = cell.value
    url = cell.hyperlink.target if cell.hyperlink else None
    if value is None:
        return '', None
    if isinstance(value, str):
        match = HYPERLINK.match(value)
        if match:
            url, value = (part.replace('""', '"') for part in match.groups())
        elif value.startswith('='):
            raise SystemExit(f'unexpected formula at {cell.parent.title}!{cell.coordinate}: {value[:80]}')
    elif isinstance(value, float) and value.is_integer():
        value = int(value)
    elif hasattr(value, 'strftime'):
        value = value.strftime('%d.%m.%Y')
    text = str(value)
    if MARKS.search(text):
        text = re.sub(r'[;\s]+$', '', MARKS.sub('', text))
    if re.search(r'(docs|drive)\.google\.', text):
        text = re.sub(r'https?://(docs|drive)\.google\.\S+', '', text).strip()
    return text, public_url(url)


def is_heading(row):
    """A section header of a source book; its counts may sit in a later column."""
    if row[1].value is not None or not row[0].value:
        return False
    return bool(BOOK_HEADING.match(str(row[0].value))) or all(c.value is None for c in row[1:15])


# Places that a family's own records name, as written in the notes of the source book.
PLACE_NOTES = [re.compile(p) for p in (
    r'^Место (?:в|по) индекс[уе] — (.+)$', r'^Место (?:невесты|жениха) — (.+)$',
    r'родил\S+ в деревне (.+)$', r'^несколько деревень: (.+)$', r'^деревня (.+)$')]
SAME_COUPLE = re.compile(r'(?:Ср\. |возможно та же пара, что )((?:NM|DU|DK|KR|ST|P)\d{3,4})[^;\n]{0,4}такие же имена супругов')
SAME_COUPLE_YEARS = 15


def named_places(text):
    for line in re.split(r'[\n;|]', text):
        for pattern in PLACE_NOTES:
            found = pattern.search(line.strip())
            if found:
                for part in found.group(1).split(', '):
                    part = re.sub(r'^по скану (.+?) \(в индексе .*$', r'\1', part)
                    yield re.sub(r'\s*\([\d–-]+\)$', '', part).strip(' .')


def spelling_map(tabs, slugs):
    """Map every spelling of a settlement, as the books write it, to its page."""
    out = {}
    for ws in tabs:
        for line in str(ws['E3'].value or '').split('\n'):
            head, _, body = line.partition(': ')
            if head == 'Написания в книгах':
                for item in body.split('; '):
                    form = re.sub(r' \([^()]*\)$', '', item).strip()
                    out.setdefault(form.casefold(), set()).add(slugs[ws.title])
    return out


def years_apart(one, other):
    if not one or not other:
        return 0
    return max(0, min(other) - max(one), min(one) - max(other))


def other_names(info):
    """All the other names a settlement goes by, for the list."""
    names = [re.sub(r' \([^()]*\)$', '', item).strip() for item in info['spellings'].split('; ') if item]
    names += [part.strip() for part in re.split(r'[;,] ', info['readings']) if part.strip()]
    names += re.findall(r'Ёсць таксама (\w+)', info['note'])
    seen = {info['hist'].casefold(), info['mod'].casefold()}
    return [n for n in names if not (n.casefold() in seen or seen.add(n.casefold()))]


def relink(group, home):
    """A copied family keeps pointing at the neighbours of its home page."""
    group = json.loads(json.dumps(group, ensure_ascii=False))
    for record in [group['head'] or {}, *group['rows']]:
        for cell in record.values():
            for piece in cell['t']:
                if piece[1] and piece[1].startswith('#'):
                    piece[1] = f'/mk/{home}{piece[1]}'
    return group


def cross_place(pages, facts, spellings):
    """Show a family on every village page its records name, not only on its home page.

    A family without any village moves to the village of a family with the same
    husband and wife, if there is one and the years allow it.
    """
    named = {}
    for number, fact in facts.items():
        found = set()
        for name in fact['places']:
            found |= spellings.get(name.casefold(), set())
        named[number] = found - {'bez-vioski'}

    moved, twin_of = set(), {}
    for number, fact in facts.items():
        if fact['home'] != 'bez-vioski':
            continue
        twins = [t for t in sorted(fact['twins']) if t in facts and facts[t]['home'] != 'bez-vioski'
                 and years_apart(fact['years'], facts[t]['years']) <= SAME_COUPLE_YEARS]
        if twins:
            moved.add(number)
            twin_of[number] = twins
            for t in twins:
                named[number] |= named[t] | {facts[t]['home']}

    groups = {}
    for slug, page in pages.items():
        for block in page['blocks']:
            for group in block['groups']:
                if group['id']:
                    groups.setdefault(group['id'], []).append(group)

    extra = {}
    for number, slugs in named.items():
        for slug in slugs - {facts[number]['home']}:
            extra.setdefault(slug, []).append(number)

    for slug, numbers in extra.items():
        cards = []
        for number in sorted(numbers):
            home = facts[number]['home']
            rows = groups[number]
            merged = {'id': number, 'head': next((g['head'] for g in rows if g['head']), None),
                      'rows': [r for g in rows for r in g['rows']]}
            card = relink(merged, home)
            if number in moved:
                twins = twin_of[number]
                first = twins[0]
                card['origin'] = {
                    'text': 'У самім запісе вёска не названа. Сям’я пастаўлена сюды, бо імёны мужа і жонкі тыя ж, '
                            'што ў сям’і ' + ', '.join(twins) + '. Гэта меркаванне.',
                    'label': pages[facts[first]['home']]['hist'] + ' · ' + first,
                    'href': f"/mk/{facts[first]['home']}#{first}",
                }
            else:
                card['origin'] = {
                    'text': 'У запісах гэтай сям’і названа і гэтая вёска. Асноўны раздзел:',
                    'label': pages[home]['hist'] or 'Вёска не пазначана',
                    'href': f'/mk/{home}#{number}',
                }
            cards.append(card)
        pages[slug]['blocks'].append({'title': 'Сем’і з іншых раздзелаў, звязаныя з гэтай вёскай',
                                      'note': '', 'groups': cards})
        pages[slug]['extra'] = len(cards)

    orphans = pages['bez-vioski']
    for block in orphans['blocks']:
        if block['title'].startswith('Сем’і з іншых'):
            continue
        kept = [g for g in block['groups'] if g['id'] not in moved]
        if len(kept) < len(block['groups']):
            gone = len({g['id'] for g in block['groups']} & moved)
            note = f'Сем’яў, паказаных цяпер на старонках вёсак: {gone}.'
            block['note'] = ' · '.join(filter(None, [block['note'], note]))
            block['groups'] = kept
    orphans['total'] -= len(moved)
    for pair in orphans['books']:
        pair[1] -= sum(1 for n in moved if facts[n]['book'] == pair[0])
    moved_to = {number: facts[twin_of[number][0]]['home'] for number in moved}
    repoint(pages, moved_to)
    return moved_to, sum(len(v) for v in extra.values())


def repoint(pages, moved_to):
    """A link to a family that left the no-village page follows it to its village."""
    for slug, page in pages.items():
        for block in page['blocks']:
            for group in block['groups']:
                for record in [group['head'] or {}, *group['rows'], {'o': {'t': [group.get('origin', {}).get('href', '')]}}]:
                    for cell in record.values():
                        for piece in cell['t']:
                            if isinstance(piece, list) and piece[1]:
                                base, _, number = piece[1].partition('#')
                                if number in moved_to and (base == '/mk/bez-vioski' or not base and slug == 'bez-vioski'):
                                    piece[1] = f'/mk/{moved_to[number]}#{number}'


# Parents and children: families joined by a «Бацькі паводле …» or «Шлюб … →» link form one kin,
# shown as a ladder of generations. «Магчыма» links are not used.
PARENT_ROLES = ('Муж', 'Жонка', 'Бацька', 'Маці')
SPOUSE_OF = {'Сын': 'Муж', 'Дачка': 'Жонка'}
CHILD_IN_LAW = {'Муж': 'муж дачкі', 'Жонка': 'жонка сына'}
GRANDCHILD = {'Сын': 'унук', 'Дачка': 'унучка'}


def plain(record, column):
    return ''.join(piece[0] for piece in record.get(column, {}).get('t', []))


def linked(row, families):
    for _, href in row.get('12', {}).get('t', []):
        number = href.partition('#')[2] if href else ''
        if number in families:
            yield number


def parent_links(families):
    """{(family, 'Муж' or 'Жонка'): the family of that spouse's parents}."""
    parents = {}
    for number, family in families.items():
        for row in family['rows']:
            role, text = plain(row, '3'), plain(row, '12')
            if role in CHILD_IN_LAW and text.startswith('Бацькі паводле'):
                for target in linked(row, families):
                    parents[number, role] = target
            elif role in SPOUSE_OF and text.casefold().startswith('шлюб'):
                for target in linked(row, families):
                    parents[target, SPOUSE_OF[role]] = number
    return parents


def person(rows, level, role, see=()):
    """One person as one line; a child's two records (at home and as a spouse) are put together."""
    cells, names = {}, []
    for row in rows:
        name = [plain(row, '4'), plain(row, '5')]
        if name not in names:
            names.append(name)
        for column, cell in row.items():
            if column not in ('3', '4', '5') and cell not in cells.setdefault(column, []):
                cells[column].append(cell)
    return {'t': 'p', 'level': level, 'role': role, 'names': names, 'cells': cells, 'see': list(see)}


def ladder(members, families, parents):
    lines, done = [], set()

    def put(number, level, child=None):
        done.add(number)
        family = families[number]
        head = family['head'] or {}
        first = head or family['rows'][0]
        lines.append({'t': 'f', 'level': level, 'id': number, 'home': family['home'],
                      'village': family['village'], 'name': plain(head, '4'),
                      'surname': plain(first, '5'), 'head': head, 'origin': family['origin']})
        rows = sorted(family['rows'], key=lambda r: PARENT_ROLES.index(plain(r, '3'))
                      if plain(r, '3') in PARENT_ROLES else len(PARENT_ROLES))
        waiting = child
        if waiting and not any(plain(r, '3') == waiting['spouse'] for r in rows):
            lines.append(person([waiting['row']], level, waiting['role'].lower()))
            waiting = None
        for row in rows:
            role = plain(row, '3')
            if role in PARENT_ROLES:
                if waiting and role == waiting['spouse']:
                    lines.append(person([waiting['row'], row], level, waiting['role'].lower()))
                    waiting = None
                elif child and role in CHILD_IN_LAW and role != child['spouse']:
                    lines.append(person([row], level, CHILD_IN_LAW[role]))
                else:
                    lines.append(person([row], level, role.lower()))
                continue
            own = [t for t in linked(row, families)
                   if role in SPOUSE_OF and parents.get((t, SPOUSE_OF[role])) == number]
            fresh = [t for t in dict.fromkeys(own) if t not in done]
            for target in fresh:
                if target not in done:
                    put(target, level + 1, {'row': row, 'role': role, 'spouse': SPOUSE_OF[role]})
            if not fresh:
                label = GRANDCHILD.get(role, role.lower()) if level else role.lower()
                lines.append(person([row], level + 1, label, dict.fromkeys(own)))

    # Roots are the couples whose parents are not known; the husband's parents come first.
    def order(root):
        children = [(c, 0 if side == 'Муж' else 1) for (c, side), p in parents.items() if p == root]
        return (*min(children), root) if children else (root, 2, root)

    roots = [n for n in members if (n, 'Муж') not in parents and (n, 'Жонка') not in parents]
    for root in sorted(roots, key=order):
        if root not in done:
            put(root, 0)
    for number in members:
        if number not in done:
            put(number, 0)
    return lines


def kin(pages, moved_to):
    """Return the kins: each with its member numbers and its ladder of lines."""
    families = {}
    for slug, page in pages.items():
        for block in page['blocks']:
            for group in block['groups']:
                # A family moved from the no-village page is at home on the card of its new village.
                if not group['id'] or group.get('origin') and moved_to.get(group['id']) != slug:
                    continue
                copy = relink(group, slug)
                family = families.setdefault(group['id'], {
                    'head': None, 'rows': [], 'home': slug, 'village': page['hist'],
                    'origin': group.get('origin')})
                family['head'] = family['head'] or copy['head']
                family['rows'] += copy['rows']
    parents = parent_links(families)

    root_of = {number: number for number in families}

    def find(number):
        while root_of[number] != number:
            root_of[number] = root_of[root_of[number]]
            number = root_of[number]
        return number

    for (child, _), parent in parents.items():
        root_of[find(child)] = find(parent)
    members = {}
    for number in sorted(families):
        members.setdefault(find(number), []).append(number)

    out = []
    for numbers in sorted(m for m in members.values() if len(m) > 1):
        lines = ladder(numbers, families, parents)
        surnames = dict.fromkeys(line['surname'] for line in lines
                                 if line['t'] == 'f' and sum(c.isalpha() for c in line['surname']) > 1)
        out.append({'id': numbers[0], 'families': numbers, 'surnames': list(surnames), 'lines': lines})
    return out, families


def gather(pages, kins):
    """Take the members of a kin out of the books of a page; the page shows the whole kin instead."""
    member = {number: one['id'] for one in kins for number in one['families']}
    for page in pages.values():
        here, origins, blocks = [], {}, []
        for block in page['blocks']:
            kept, taken = [], set()
            for group in block['groups']:
                number = group['id']
                if number not in member:
                    kept.append(group)
                    continue
                if member[number] not in here:
                    here.append(member[number])
                if group.get('origin'):
                    origins[number] = group['origin']
                else:
                    taken.add(number)
            if taken:
                note = f'Сем’яў, паказаных вышэй разам з роднымі: {len(taken)}.'
                block['note'] = ' · '.join(filter(None, [block['note'], note]))
            block['groups'] = kept
            if kept or taken or not block['title'].startswith('Сем’і з іншых'):
                blocks.append(block)
        page.update(blocks=blocks, kins=here, origins=origins)


# The list of surnames: a family or a kin belongs to a surname through its members and through
# godparents or witnesses. Women's forms and forms without diacritics are one surname.
GIVEN = {'Anna', 'Jan', 'Józef', 'Marianna', 'Maryanna', 'Michał'}
MALE_ROLES = {'муж', 'сын', 'унук', 'муж дачкі', 'бацька', 'памерлы'}
GODPARENT = 'хросны або сведка'


def fold(word):
    word = word.replace('ł', 'l').replace('Ł', 'L')
    plain_word = ''.join(c for c in unicodedata.normalize('NFKD', word) if not unicodedata.combining(c))
    return re.sub(r'(?<=[aeiou])y', 'j', plain_word.casefold()).replace('x', 'ks')


def is_word(word):
    return (len(word) > 2 and word[0].isupper() and not CYR.search(word)
            and all(c.isalpha() or c in "-'’" for c in word))


def surname_words(text):
    """The surnames written in a surname cell: brackets and question marks are not part of them."""
    text = re.sub(r'\([^)]*\)?', ' ', text).replace('[', '').replace(']', '').replace('?', '')
    return [w for w in re.split(r'[\s/,;]+', text) if is_word(w)]


def godparents(text, given):
    """(name as written, surnames) of every godparent or witness in a cell."""
    for part in re.split(r'[;·\n]', text):
        name = re.sub(r'\s*→.*$', '', part).strip()
        main = re.sub(r'\([^)]*\)?|\[\?\]', ' ', name).split(',')[0]
        if CYR.search(main) or '…' in main or '..' in main:
            continue
        words = main.replace('[', '').replace(']', '').replace('?', '').split()
        if not words:
            continue
        if '/' in words[1:-1]:
            at = words.index('/', 1)
            found = [words[at - 1], words[at + 1]]
        elif len(words) == 1:
            found = [] if fold(words[0]) in given else words
        else:
            found = words[-1:]
            if len(words) > 2 and re.search(r'(icz|ski|ska|cki|cka)$', words[-2]):
                found = words[-2:]
        # «Anna Marianna» is two first names, not a surname.
        found = [w for w in found if is_word(w) and not (len(words) > 1 and w in GIVEN)]
        if found:
            yield name, words[0], found


def base_form(word, male):
    """The form a man of the family would carry."""
    if re.search(r'(sk|ck|dzk)a$', word):
        return word[:-1] + 'i'
    if fold(word) in male:
        return word
    for ending in ('ówna', 'owna', 'ewna', 'owa', 'ewa', 'ianka', 'anka', 'ina', 'yna'):
        if not word.endswith(ending):
            continue
        stem = word[:-len(ending)]
        tries = [stem, stem + 'a', stem + 'o']
        if stem.endswith('dz'):
            tries.append(stem[:-1] + 'a')
        if ending in ('ina', 'yna'):
            tries = tries[1:]
        for one in tries:
            if len(one) > 2 and fold(one) in male:
                return one
        if ending in ('ówna', 'owna', 'ewna', 'owa', 'ewa') and re.search(r'(icz|czyk|czuk|szyk|ik|uk|yk)$', stem):
            return stem
        if ending in ('ówna', 'owna') and len(stem) > 2:
            return stem
    if word.endswith('a'):
        for ending in ('y', 'i'):
            if fold(word[:-1] + ending) in male:
                return word[:-1] + ending
    return word


def occurrences(families, kins):
    """Every person of every unit: (unit, family, role, name, surnames, index surname, godparents)."""
    member = {number for one in kins for number in one['families']}
    for one in kins:
        unit, family = f"K{one['id']}", ''
        for line in one['lines']:
            if line['t'] == 'f':
                family = line['id']
                continue
            god = '; '.join(''.join(p[0] for p in cell['t']) for cell in line['cells'].get('13', []))
            index = ' '.join(''.join(p[0] for p in cell['t']) for cell in line['cells'].get('6', []))
            yield (unit, family, line['role'], line['names'][0][0],
                   [n[1] for n in line['names']], index, god)
    for number, one in families.items():
        if number in member:
            continue
        for row in one['rows']:
            yield (f'F{number}', number, plain(row, '3').lower(), plain(row, '4'),
                   [plain(row, '5')], plain(row, '6'), plain(row, '13'))


def surname_index(families, kins):
    records = list(occurrences(families, kins))
    given = {fold(w) for r in records for w in r[3].split()}
    male = set()
    for _, _, role, _, surnames, _, god in records:
        if role in MALE_ROLES:
            male.update(fold(w) for text in surnames for w in surname_words(text))
        for _, first, found in godparents(god, given):
            if not first.endswith(('a', 'ae')):
                male.update(fold(w) for w in found)
    male |= {fold(base_form(w, male)) for _, _, _, _, surnames, _, _ in records
             for text in surnames for w in surname_words(text) if re.search(r'(sk|ck|dzk)a$', w)}

    forms, shown, aliases, units = {}, {}, {}, {}

    def add(word, unit, hit):
        base = base_form(word, male)
        key = re.sub(r'[^a-z-]', '', fold(base))
        if not key:
            return
        forms.setdefault(key, {}).setdefault(word, 0)
        forms[key][word] += 1
        shown.setdefault(key, {}).setdefault(base, 0)
        shown[key][base] += 1
        hits = units.setdefault(key, {}).setdefault(unit, [])
        if hit not in hits:
            hits.append(hit)
        return key

    for unit, family, role, name, surnames, index, god in records:
        for position, text in enumerate(surnames):
            for word in surname_words(text):
                key = add(word, unit, {'family': family, 'role': role, 'who': f'{name} {word}'.strip()})
                if key and not position:
                    aliases.setdefault(key, set()).update(surname_words(index))
        child = ' '.join(filter(None, [name, surnames[0] if surnames else '']))
        for who, _, found in godparents(god, given):
            for word in found:
                add(word, unit, {'family': family, 'role': GODPARENT, 'who': who, 'of': child})

    listing, details = [], {}
    for key in sorted(units):
        # The commonest form; of two as common, the one written with diacritics.
        name = max(shown[key], key=lambda w: (shown[key][w], sum(ord(c) > 127 for c in w), w))
        others = sorted(w for w in forms[key] if w != name)
        # The index column also holds other people's surnames; keep only other spellings of this one.
        index = sorted(w for w in aliases.get(key, ()) if w != name and w not in forms[key]
                       and difflib.SequenceMatcher(None, key, fold(base_form(w, male))).ratio() >= 0.7)
        entries = []
        for unit, hits in units[key].items():
            number = unit[1:]
            entry = {'id': number, 'kin': unit[0] == 'K',
                     'member': any(h['role'] != GODPARENT for h in hits), 'hits': hits}
            if unit[0] == 'F':
                entry['home'] = families[number]['home']
            entries.append(entry)
        entries.sort(key=lambda e: (not e['member'], not e['kin'], e['id']))
        listing.append({'slug': key, 'name': name, 'forms': others, 'index': index, 'count': len(entries)})
        details[key] = {'name': name, 'words': sorted({name, *others}), 'forms': others, 'units': entries}
    return listing, details


def build(source, target):
    book = openpyxl.load_workbook(source)
    index_sheet = book.worksheets[0]
    tabs = book.worksheets[1:]

    # The xlsx export cuts long tab names, so tabs are matched by the settlement code in E1.
    by_code = {}
    for ws in tabs:
        match = re.match(r'([MU]\d+) ·', str(ws['E1'].value or ''))
        by_code[match.group(1) if match else ''] = ws.title

    places, mentioned, slugs = [], [], {}
    used = set()
    for row in index_sheet.iter_rows(min_row=2):
        tab, code, hist, mod, status = ('' if c.value is None else str(c.value) for c in row[:5])
        if code and tab != '—' and code in by_code:
            tab = by_code[code]
            counts = [int(float(c.value or 0)) for c in row[6:11]]
            slug = slugify(hist) or code.lower()
            if slug in used:
                slug = f'{slug}-{code.lower()}'
            used.add(slug)
            slugs[tab] = slug
            places.append({'slug': slug, 'tab': tab, 'code': code, 'hist': hist, 'mod': mod,
                           'status': status, 'total': sum(counts), 'counts': counts})
        elif tab == '—' and code:
            mentioned.append({'code': code, 'hist': modern(hist),
                              'mod': '' if mod == 'Не установлено' else modern(mod),
                              'status': STATUS.get(status, '')})
    orphan_tabs = [ws for ws in tabs if ws.title not in slugs]
    if len(orphan_tabs) != 1:
        raise SystemExit(f'tabs without an index row: {[ws.title for ws in orphan_tabs]}')
    for ws in orphan_tabs:
        ids = {str(r[1].value) for r in ws.iter_rows(min_row=5) if r[1].value}
        counts = []
        for name in BOOKS:
            counts.append(len({str(r[1].value) for r in ws.iter_rows(min_row=5)
                               if r[1].value and str(r[2].value).startswith(name)}))
        slugs[ws.title] = 'bez-vioski'
        places.append({'slug': 'bez-vioski', 'tab': ws.title, 'code': '', 'hist': '', 'mod': '',
                       'status': '', 'total': len(ids), 'counts': counts})

    families = {}
    for ws in tabs:
        for row in ws.iter_rows(min_row=5):
            if row[1].value and FAMILY_ID.fullmatch(str(row[1].value)):
                families.setdefault(str(row[1].value), slugs[ws.title])

    target = Path(target)
    if target.exists():
        shutil.rmtree(target)
    (target / 'places').mkdir(parents=True)

    total_rows = 0
    pages, facts = {}, {}
    spellings_map = spelling_map(tabs, slugs)
    for place in places:
        ws = book[place['tab']]
        slug = place['slug']
        meta = str(ws['E1'].value or '')
        kind = re.search(r'тип: (.*?) ·', meta)
        kinds = []
        for name in (kind.group(1).split(', ') if kind else []):
            if name not in TYPES:
                raise SystemExit(f'unknown type {name!r}')
            if TYPES[name]:
                kinds.append(TYPES[name])

        spellings = readings = note = ''
        for line in str(ws['E3'].value or '').split('\n'):
            head, _, body = line.partition(': ')
            if head == 'Написания в книгах':
                for ru, be in zip(BOOKS, BOOKS_BE):
                    body = body.replace(ru, be)
                spellings = body
            elif head == 'Чтения в актах':
                readings = body
            elif head == 'Пояснение':
                note = NOTES.get(body.strip())
                if note is None:
                    missing['NOTE ' + body[:60]] = 1
                    note = body
            elif line.strip():
                note = 'Сем’і і запісы, дзе вёска не пазначана.'

        links = []
        for cell in ws[4]:
            text, url = cell_value(cell)
            if url and text:
                links.append([label(text), url])

        blocks = []
        for row in ws.iter_rows(min_row=5):
            if all(c.value is None for c in row):
                continue
            if is_heading(row):
                title, _ = cell_value(row[0])
                remark = ' · '.join(cell_value(c)[0] for c in row[1:] if c.value is not None)
                blocks.append({'title': tr(title), 'note': tr(remark) if remark else '', 'groups': []})
                continue
            if not blocks:
                blocks.append({'title': '', 'note': '', 'groups': []})
            # «Смерти без семьи» opens a list of deaths that belong to no family.
            if row[1].value is None and str(row[3].value or '').startswith('Смерти без семьи'):
                caption = ' · '.join(tr(str(c.value)) for c in row[3:5] if c.value is not None)
                blocks[-1]['groups'].append({'id': '', 'title': caption, 'head': None, 'rows': []})
                continue
            total_rows += 1
            number = str(row[1].value or '')
            groups = blocks[-1]['groups']
            if not groups or groups[-1]['id'] != number:
                groups.append({'id': number, 'head': None, 'rows': []})
            group = groups[-1]

            if number:
                fact = facts.setdefault(number, {'home': slug, 'places': set(), 'twins': set(), 'years': [], 'book': ''})
                remarks = str(row[15].value or '')
                if row[15].comment:
                    remarks += '\n' + row[15].comment.text
                fact['places'].update(named_places(remarks))
                fact['twins'].update(SAME_COUPLE.findall(remarks))
                for cell in row[8:11]:
                    text = str(cell.value or '')
                    if not text.startswith('около'):
                        fact['years'] += [int(y) for y in re.findall(r'\b(?:1[678]|19)\d\d\b', text)]
                if not fact['book']:
                    fact['book'] = next((be for ru, be in zip(BOOKS, BOOKS_BE) if str(row[2].value).startswith(ru)), '')

            record = {}
            for position, cell in enumerate(row[:20]):
                if position == 1:
                    continue
                text, url = cell_value(cell)
                comment = cell.comment.text.strip() if cell.comment else ''
                if not text and not comment:
                    continue
                if position >= 17:
                    text = tr(text)
                    record[str(position)] = {'t': [[text or 'скан', url]]}
                else:
                    if position not in (4, 5, 6, 13) or CYR.search(text):
                        text = tr(text)
                    pieces = [[text, url]] if url else segments(text, families, slug)
                    record[str(position)] = {'t': pieces}
                if comment:
                    record[str(position)]['n'] = tr(comment)
            if str(row[3].value).strip() == 'СЕМЬЯ' and group['head'] is None:
                group['head'] = record
            else:
                group['rows'].append(record)

        info = {
            'slug': slug,
            'hist': modern(place['hist']),
            'mod': '' if place['mod'] == 'Не установлено' else modern(place['mod']),
            'status': STATUS.get(place['status'], ''),
            'kind': ', '.join(kinds),
            'total': place['total'],
            'books': [[be, n] for be, n in zip(BOOKS_BE, place['counts']) if n],
            'spellings': spellings,
            'readings': readings,
            'note': note,
            'links': links,
        }
        pages[slug] = {**info, 'extra': 0, 'blocks': blocks}
        place.update(info)

    moved, copies = cross_place(pages, facts, spellings_map)
    kins, families_by_number = kin(pages, moved)
    listing_of_surnames, surname_details = surname_index(families_by_number, kins)
    gather(pages, kins)
    (target / 'surnames.json').write_text(
        json.dumps(listing_of_surnames, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    (target / 'surname_units.json').write_text(
        json.dumps(surname_details, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    print(f'surnames {len(listing_of_surnames)}')
    (target / 'kins').mkdir()
    for one in kins:
        (target / 'kins' / f"{one['id']}.json").write_text(
            json.dumps(one, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    print(f"kins {len(kins)} with families {sum(len(k['families']) for k in kins)}")
    for slug, page in pages.items():
        (target / 'places' / f'{slug}.json').write_text(
            json.dumps(page, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    print(f'families moved out of no-village: {len(moved)}; copies on other village pages: {copies}')

    listing = [{**{k: pages[p['slug']][k] for k in ('slug', 'hist', 'mod', 'status', 'total', 'books')},
                'names': other_names(pages[p['slug']])}
               for p in places if p['slug'] != 'bez-vioski']
    orphan = pages.get('bez-vioski')
    (target / 'index.json').write_text(json.dumps({
        'places': listing,
        'orphans': orphan['total'] if orphan else 0,
        'mentioned': mentioned,
        'families': len(families),
    }, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')

    print(f'places {len(listing)} families {len(families)} rows {total_rows} mentioned {len(mentioned)}')
    dump = ''.join(p.read_text(encoding='utf-8') for p in target.rglob('*.json'))
    print('research marks left:', dump.count('★'))
    print('google links left:', len(re.findall(r'(docs|drive)\.google', dump)))
    print('missing translations:', len(missing))
    for key in list(missing)[:40]:
        print('  ', key[:120])
    leftovers = sorted(set(re.findall(r'[^"\[\]{}]{0,30}[ИиЩщЪъ][^"\[\]{}]{0,30}', dump)))
    print('strings with Russian-only letters:', len(leftovers))
    for item in leftovers[:40]:
        print('  ', item)


if __name__ == '__main__':
    build(sys.argv[1], sys.argv[2])
