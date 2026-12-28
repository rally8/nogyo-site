"""公式ページの変更と農林水産省の新着公募を調べ、auto.json と state.json に書く。標準ライブラリだけで動く。

- 監視するページは index.html の各制度の u: から読み取る
- index.html の CD（情報を確認した日）を新しくすると、その時点の内容を新しい基準にする
"""
import datetime, hashlib, json, pathlib, re, sys, time, urllib.error, urllib.request
from html.parser import HTMLParser
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlsplit

ROOT = pathlib.Path(__file__).resolve().parent.parent
NEWS = 'https://www.maff.go.jp/j/supply/hozyo/index.html'
JST = datetime.timezone(datetime.timedelta(hours=9))
TODAY = datetime.datetime.now(JST).date().isoformat()
SKIP = {'script', 'style', 'noscript', 'nav', 'header', 'footer', 'svg', 'template'}
BLOCK = {'p', 'div', 'li', 'tr', 'td', 'th', 'dt', 'dd', 'br', 'h1', 'h2', 'h3', 'h4', 'h5', 'section', 'table', 'ul', 'ol'}


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip, self.out = [], []

    def handle_starttag(self, tag, attrs):
        if tag in SKIP:
            self.skip.append(tag)
        elif tag in BLOCK:
            self.out.append('\n')

    def handle_endtag(self, tag):
        if tag in self.skip:
            while self.skip.pop() != tag:
                pass
        elif tag in BLOCK:
            self.out.append('\n')

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def body(html):
    """本文だけの行。目印の中身が少なすぎるときはページ全体を使う"""
    m = max(re.findall(r'<main\b.*?</main>', html, re.S | re.I), key=len, default='')
    i = html.rfind('id="main_content"')
    part = m or (html[html.find('>', i) + 1:] if i > 0 else '')
    ls = lines(part) if part else []
    return ls if sum(map(len, ls)) >= 200 else lines(html)


def lines(html):
    p = Text()
    p.feed(html)
    return [x for x in (re.sub(r'\s+', ' ', y).strip() for y in ''.join(p.out).split('\n')) if x]


def get(url):
    q = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (compatible; page-change-checker)'})
    with urllib.request.urlopen(q, timeout=40) as r:
        b, cs = r.read(), r.headers.get_content_charset()
    if not cs:
        m = re.search(rb'charset=["\']?([\w-]+)', b[:3000])
        cs = m.group(1).decode() if m else 'utf-8'
    return b.decode(cs, 'replace')


def sources():
    s = (ROOT / 'index.html').read_text(encoding='utf-8')
    const = dict(re.findall(r"\b(M|K0|KO)='(https://[^']+)'", s))
    urls = []
    for name, tail, full in re.findall(r"\bu:(?:(M|K0|KO)(?:\+'([^']*)')?|'(https://[^']+)')\}", s):
        u = full or const[name] + tail
        if u not in urls:
            urls.append(u)
    return urls, re.search(r"const CD='([\d-]+)'", s).group(1)


def load(name):
    try:
        return json.loads((ROOT / name).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def save(name, v):
    (ROOT / name).write_text(json.dumps(v, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')


def date(s):
    m = re.search(r'令和\s*(\d+|元)年\s*(\d+)月\s*(\d+)日', s)
    if not m:
        return ''
    y = 1 if m[1] == '元' else int(m[1])
    return f'{2018 + y}-{int(m[2]):02}-{int(m[3]):02}'


def news(html):
    out = []
    for tr in re.findall(r'<tr\b.*?</tr>', html, re.S | re.I):
        td = re.findall(r'<td\b.*?</td>', tr, re.S | re.I)
        a = re.search(r'<a\s[^>]*href="([^"#]+)"[^>]*>(.*?)</a>', td[2], re.S | re.I) if len(td) == 3 else None
        if not a:
            continue
        t = ' '.join(lines(a[2]))
        d, end = date(' '.join(lines(td[0]))), date(' '.join(lines(td[1])))
        if t and d and end >= TODAY and '結果' not in t:
            out.append({'d': d, 'end': end, 't': t, 'u': urljoin(NEWS, a[1])})
    return sorted(out, key=lambda x: x['end'])


def fetch_all(urls):
    """別のサイトは同時に、同じサイトは1秒あけて順番に読む"""
    hosts, got = {}, {}
    for u in urls:
        hosts.setdefault(urlsplit(u).netloc, []).append(u)

    def run(us):
        for i, u in enumerate(us):
            if i:
                time.sleep(1)
            try:
                got[u] = get(u)
            except Exception as e:
                got[u] = e
    with ThreadPoolExecutor(6) as ex:
        list(ex.map(run, hosts.values()))
    return got


def main():
    urls, cd = sources()
    if not urls:
        sys.exit('index.html から公式ページのURLを読み取れません')
    old, state = load('auto.json'), load('state.json')
    pages, base, got = {}, {}, fetch_all(urls + [NEWS])
    for u in urls:
        p = dict(old.get('pages', {}).get(u, {}))
        b = state.get(u)
        p.pop('err', None)
        try:
            if isinstance(got[u], Exception):
                raise got[u]
            ls = body(got[u])
            if sum(map(len, ls)) < 200:
                raise ValueError('本文が短すぎます')
            hs = [hashlib.sha1(x.encode()).hexdigest()[:12] for x in ls]
            if not b or b['cd'] != cd:
                b, p = {'cd': cd, 'h': sorted(set(hs))}, {}
            seen = set(b['h'])
            add = [x for x, h in zip(ls, hs) if h not in seen]
            if add or seen - set(hs):
                p.setdefault('changed', TODAY)
                p['add'] = [x[:80] for x in add[:3]]
            else:
                p.pop('changed', None)
                p.pop('add', None)
            p['ok'] = TODAY
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                p.setdefault('changed', TODAY)
                p['add'] = ['ページが見つかりません']
            p['err'] = f'HTTP {e.code}'
        except Exception as e:
            p['err'] = type(e).__name__
        pages[u] = p
        if b:
            base[u] = b
        print(('変更' if p.get('changed') else '同じ') if 'err' not in p else '失敗 ' + p['err'], u)
    out = {'updated': TODAY, 'pages': pages, 'news': old.get('news', []), 'newsOk': old.get('newsOk', '')}
    try:
        html = got[NEWS]
        if isinstance(html, Exception):
            raise html
        if '参加締切日' not in html:
            raise ValueError('一覧の形が変わりました')
        out['news'], out['newsOk'] = news(html), TODAY
        print('公募', len(out['news']), '件')
    except Exception as e:
        print('公募一覧を取得できません', e)
    save('auto.json', out)
    save('state.json', base)
    if all('err' in p for p in pages.values()):
        sys.exit('すべてのページを読めませんでした')


if __name__ == '__main__':
    main()
