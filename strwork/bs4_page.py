"""BeautifulSoup over a generated 300 KB news-style page: parse it, then the
usual queries (find_all with names, classes and attribute filters, attribute
reads, get_text, CSS select through soupsieve). Variant 'html.parser' uses
the standard library's pure-Python tokeniser; 'lxml' uses lxml's C parser.

    python strwork/bs4_page.py [html.parser|lxml]
"""
import sys
import time

from bs4 import BeautifulSoup

ITERATIONS = 5

WORDS = ('the of and to in is was for on that with as by at from this it are be an have '
         'or which one had not but what all were when we there can been has more if will '
         'government minister report market week city council police school health club '
         'season league water energy price rates bank café über naïve résumé').split()


def rnd(seed):
    return (seed * 1103515245 + 12345) & 0x7fffffff


def text(seed, n):
    out = []
    for _ in range(n):
        seed = rnd(seed)
        w = WORDS[seed % len(WORDS)]
        if seed % 37 == 0:
            w += ' &amp;'
        elif seed % 41 == 0:
            w = '&ldquo;%s&rdquo;' % w
        elif seed % 43 == 0:
            w += '&nbsp;&mdash;'
        out.append(w)
    return ' '.join(out), seed


def page(n_articles=160):
    seed = 3
    parts = ['<!DOCTYPE html>\n<html lang="en-GB">\n<head>\n<meta charset="utf-8">\n'
             '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
             '<title>The Example Herald &ndash; News</title>\n'
             '<link rel="stylesheet" href="/static/css/site.css?v=3f9a">\n'
             '<script type="application/ld+json">{"@context": "https://schema.org", "@type": "NewsMediaOrganization"}</script>\n'
             '<script>window.dataLayer = window.dataLayer || []; if (a < b && c > d) { go(); }</script>\n'
             '<style>body { margin: 0 } .lead > p { font-size: 1.2em }</style>\n</head>\n'
             '<body class="home layout-wide" data-page-id="1043">\n<header id="top">\n<nav class="main-nav" aria-label="Sections">\n<ul>\n']
    for s in ('News', 'UK', 'World', 'Business', 'Politics', 'Tech', 'Science', 'Health', 'Sport', 'Culture'):
        parts.append('<li class="nav-item"><a class="nav-link" href="/%s/" data-track="nav-%s">%s</a></li>\n'
                     % (s.lower(), s.lower(), s))
    parts.append('</ul>\n</nav>\n</header>\n<main id="content" role="main">\n')
    for i in range(n_articles):
        seed = rnd(seed)
        section = ('news', 'world', 'sport', 'business')[seed % 4]
        headline, seed = text(seed, 8 + seed % 6)
        parts.append('<article class="story story--%s%s" id="story-%d" data-id="%d">\n'
                     % (section, ' story--featured' if seed % 9 == 0 else '', i, 50000 + i))
        parts.append('<!-- story %d -->\n<h2 class="story__headline"><a href="/%s/2026/12/%d/%s" title="%s">%s</a></h2>\n'
                     % (i, section, i % 28 + 1, headline.split()[0].lower(), headline.split()[-1], headline))
        parts.append('<p class="byline">By <span class="author" itemprop="author">%s %s</span> &middot; '
                     '<time datetime="2026-12-%02dT%02d:%02d:00Z">%d hours ago</time></p>\n'
                     % (WORDS[seed % 20].title(), WORDS[(seed >> 5) % 40].title(), i % 28 + 1,
                        seed % 24, seed % 60, seed % 23 + 1))
        if seed % 3 == 0:
            parts.append('<figure><img src="/img/%d.jpg" alt="%s" width="640" height="360" loading="lazy">'
                         '<figcaption>%s</figcaption></figure>\n' % (i, headline[:30], headline[:50]))
        parts.append('<div class="story__body lead">\n')
        for p in range(2 + seed % 4):
            body, seed = text(seed, 30 + seed % 40)
            words = body.split(' ')
            k = seed % len(words)
            words[k] = '<a href="https://example.org/ref/%d/%d" rel="nofollow">%s</a>' % (i, p, words[k])
            if len(words) > 8:
                words[3] = '<em>%s</em>' % words[3]
                words[7] = '<strong class="kw">%s</strong>' % words[7]
            parts.append('<p>%s</p>\n' % ' '.join(words))
        parts.append('</div>\n<ul class="tags">')
        for t in range(seed % 4):
            seed = rnd(seed)
            parts.append('<li><a class="tag" href="/tag/%s">%s</a></li>' % (WORDS[seed % 30], WORDS[seed % 30]))
        parts.append('</ul>\n</article>\n')
        if i % 50 == 49:
            parts.append('<table class="scores"><caption>Results</caption><thead><tr><th>Home</th><th>Score</th><th>Away</th></tr></thead><tbody>\n')
            for r in range(20):
                seed = rnd(seed)
                parts.append('<tr><td class="team">%s</td><td class="score">%d&ndash;%d</td><td class="team">%s</td></tr>\n'
                             % (WORDS[seed % 50].title(), seed % 5, (seed >> 4) % 5, WORDS[(seed >> 8) % 50].title()))
            parts.append('</tbody></table>\n')
    parts.append('</main>\n<footer><p>&copy; 2026 The Example Herald. <a href="/terms">Terms</a> | '
                 '<a href="/privacy">Privacy</a></p></footer>\n</body>\n</html>\n')
    return ''.join(parts)


def make(variant='html.parser'):
    html = page()

    def run():
        soup = BeautifulSoup(html, variant)
        links = soup.find_all('a', href=True)
        hrefs = [a['href'] for a in links]
        external = [h for h in hrefs if h.startswith('https://')]
        stories = soup.find_all('article', class_='story')
        heads = [s.find('h2').get_text(strip=True) for s in stories]
        ids = [s.get('data-id') for s in stories]
        featured = soup.select('article.story--featured h2 a')
        paras = soup.select('div.lead > p')
        words = sum(len(p.get_text().split()) for p in paras)
        times = [t['datetime'] for t in soup.find_all('time')]
        scores = [td.string for td in soup.find_all('td', class_='score')]
        body = soup.body.get_text(' ', strip=True)
        return (len(links) + len(external) * 7 + sum(map(len, heads)) + len(ids) + len(featured) * 11
                + words + len(times) + len(scores) * 13 + len(body))
    return run


if __name__ == '__main__':
    fn = make(sys.argv[1] if len(sys.argv) > 1 else 'html.parser')
    t1 = time.time()
    check = 0
    for _ in range(ITERATIONS):
        check = fn()
    print('check %d' % check)
    print(time.time() - t1)
