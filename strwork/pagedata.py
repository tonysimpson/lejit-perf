"""The data jinja_page.py and django_page.py render: 2000 orders (dicts
holding Customer instances) and 150 blog posts (dicts with Author instances,
nested lists of comment dicts), generated the same way every run."""


WORDS = ('alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike '
         'november oscar papa quebec romeo sierra tango uniform victor whiskey xray yankee '
         'zulu & <b> "quoted" it\'s café naïve über').split()
STATUS = ['paid', 'pending', 'shipped', 'refunded', 'cancelled']


class Customer:
    def __init__(self, id, name):
        self.id = id
        self.name = name


class Author:
    def __init__(self, name):
        self.name = name
        self.slug = name.lower().replace(' ', '-')


def words(seed, n):
    out = []
    for _ in range(n):
        seed = (seed * 1103515245 + 12345) & 0x7fffffff
        out.append(WORDS[seed % len(WORDS)])
    return ' '.join(out), seed


def orders(n):
    customers = [Customer(i, words(i * 7 + 1, 2)[0].title()) for i in range(200)]
    out = []
    seed = 1
    for i in range(n):
        seed = (seed * 1103515245 + 12345) & 0x7fffffff
        c = customers[seed % 200]
        note, seed = words(seed, seed % 9)
        out.append({'id': 10000 + i, 'customer': c,
                    'email': '%s.%d@Example.COM' % (c.name.split()[0], i % 97),
                    'date': '2026-%02d-%02d' % (seed % 12 + 1, seed % 28 + 1),
                    'status': STATUS[seed % 5], 'items': list(range(seed % 7)),
                    'total': (seed % 100000) / 100.0 - (50.0 if seed % 13 == 0 else 0.0),
                    'currency': 'GBP' if seed % 4 else 'EUR', 'note': note,
                    'tags': words(seed, seed % 4)[0].split()})
    return out


def posts(n):
    authors = [Author(words(i * 3 + 5, 2)[0].title()) for i in range(20)]
    out = []
    seed = 7
    for i in range(n):
        seed = (seed * 1103515245 + 12345) & 0x7fffffff
        title, seed = words(seed, 6)
        body = []
        for _ in range(seed % 5 + 2):
            para, seed = words(seed, 40)
            body.append(para)
        comments = []
        for j in range(seed % 12):
            text, seed = words(seed, seed % 30 + 3)
            comments.append({'who': authors[seed % 20].name, 'when': '%d hours ago' % (seed % 48),
                             'text': text, 'parent': j % 3 == 2, 'likes': seed % 4})
        tags = words(seed, seed % 5)[0].split()
        out.append({'id': i, 'url': '/p/%d' % i, 'title': title.capitalize(),
                    'author': authors[seed % 20], 'date': '2026-11-%02d' % (i % 28 + 1),
                    'tags': tags, 'body': body, 'comments': comments})
    return out


SITE = {'name': 'Example & Co', 'static': '/static', 'year': 2026,
        'tagline': 'Things worth reading, <em>and</em> some that are not',
        'nav': [{'url': u, 'title': t} for u, t in
                [('/', 'Home'), ('/orders', 'Orders'), ('/blog', 'Blog'), ('/about', 'About us')]]}
