"""Django template rendering. Variant 'simple' is pyperformance's
django_template (a 100 by 100 table of ints through |escape); 'esc' and
'noesc' render the same two pages as jinja_page.py (the 2000-row order table
with an {% include %} per row, and the blog page with nested loops), through
template inheritance, filters and {% cycle %}, with autoescape on or off.
A suffix '_N' (esc_10) renders a tenth (an Nth) of the rows and posts, for
slow censuses.

    python strwork/django_page.py [simple|esc|noesc]
"""
import sys
import time

import django
import django.conf

from pagedata import SITE, orders, posts

ITERATIONS = 10

TEMPLATES = {
    'base.html': '''<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{% block title %}{{ site.name }}{% endblock %}</title>
<link rel="stylesheet" href="{{ site.static }}/main.css"></head>
<body class="{{ body_class|default:'page' }}">
<nav>{% for link in site.nav %}<a href="{{ link.url }}"{% if link.url == current %} class="active"{% endif %}>{{ link.title }}</a>{% endfor %}</nav>
<main>{% block content %}{% endblock %}</main>
<footer>&copy; {{ site.year }} {{ site.name }} &middot; {{ site.tagline|truncatechars:40 }}</footer>
</body></html>
''',
    'row.html': '''<tr id="o{{ order.id }}" class="{% cycle 'odd' 'even' %}">
<td>{{ order.id }}</td><td><a href="/customers/{{ order.customer.id }}">{{ order.customer.name }}</a></td>
<td>{{ order.email|lower }}</td><td>{{ order.date }}</td><td><span class="badge badge-{{ order.status|lower }}">{{ order.status|capfirst }}</span></td>
<td>{{ order.items|length }}</td><td><span class="money {% if order.total < 0 %}neg{% else %}pos{% endif %}">{{ order.total|floatformat:2 }} {{ order.currency }}</span></td>
<td>{{ order.note|default:''|truncatechars:30 }}</td><td>{{ order.tags|join:', ' }}</td></tr>
''',
    'table.html': '''{% extends 'base.html' %}
{% block title %}Orders &ndash; {{ block.super }}{% endblock %}
{% block content %}
<h1>{{ heading|title }}</h1>
<table class="orders"><thead><tr>{% for h in headers %}<th>{{ h }}</th>{% endfor %}</tr></thead>
<tbody>
{% for order in orders %}{% include 'row.html' %}{% endfor %}
</tbody></table>
<p>{{ orders|length }} orders</p>
{% endblock %}
''',
    'blog.html': '''{% extends 'base.html' %}
{% block content %}
{% for post in posts %}
<article id="post-{{ post.id }}">
<h2><a href="{{ post.url }}">{{ post.title }}</a></h2>
<p class="meta">by <a href="/u/{{ post.author.slug }}">{{ post.author.name }}</a> on {{ post.date }}
{% if post.tags %} in {% for tag in post.tags %}<a class="tag" href="/t/{{ tag }}">#{{ tag }}</a>{% if not forloop.last %}, {% endif %}{% endfor %}{% endif %}</p>
<div class="body">{% for para in post.body %}<p>{{ para }}</p>
{% endfor %}</div>
{% if post.comments %}<section class="comments"><h3>{{ post.comments|length }} comment{{ post.comments|length|pluralize }}</h3>
<ul>{% for c in post.comments %}<li class="{% if c.parent %}reply{% else %}top{% endif %}"><b>{{ c.who }}</b> {{ c.when }}: {{ c.text }}
{% if c.likes > 0 %}<span class="likes">{{ c.likes }} like{{ c.likes|pluralize }}</span>{% endif %}</li>
{% endfor %}</ul></section>{% endif %}
</article>
{% endfor %}
{% endblock %}
''',
    'simple.html': '''<table>
{% for row in table %}
<tr>{% for col in row %}<td>{{ col|escape }}</td>{% endfor %}</tr>
{% endfor %}
</table>
    ''',
}


def setup(autoescape):
    if not django.conf.settings.configured:
        django.conf.settings.configure(TEMPLATES=[{
            'BACKEND': 'django.template.backends.django.DjangoTemplates',
            'OPTIONS': {'autoescape': autoescape,
                        'loaders': [('django.template.loaders.locmem.Loader', TEMPLATES)]}}])
        django.setup()


def make(variant='esc'):
    variant, _, part = variant.partition('_')
    part = int(part or 1)
    setup(variant != 'noesc')
    from django.template import engines
    engine = engines['django']
    if variant == 'simple':
        tmpl = engine.get_template('simple.html')
        ctx = {'table': [range(100) for _ in range(100)]}

        def run():
            return len(tmpl.render(ctx))
        return run
    table = engine.get_template('table.html')
    blog = engine.get_template('blog.html')
    rows = orders(2000 // part)
    ps = posts(150 // part)
    headers = ['Order', 'Customer', 'Email', 'Date', 'Status', 'Items', 'Total', 'Note', 'Tags']

    def run():
        a = table.render({'site': SITE, 'current': '/orders', 'heading': 'recent orders',
                          'headers': headers, 'orders': rows})
        b = blog.render({'site': SITE, 'current': '/blog', 'body_class': 'blog', 'posts': ps})
        return len(a) * 1000003 + len(b)
    return run


if __name__ == '__main__':
    fn = make(sys.argv[1] if len(sys.argv) > 1 else 'esc')
    t1 = time.time()
    check = 0
    for _ in range(ITERATIONS):
        check = fn()
    print('check %d' % check)
    print(time.time() - t1)
