"""jinja2 rendering of two realistic pages: a table of 2000 order rows (item
and attribute access, filters, a macro per cell, an {% include %} per row)
and a blog page (posts, their comments and tags in nested loops, user text
full of characters that need escaping, template inheritance). Variant 'esc'
renders with autoescape on, 'noesc' with it off.

Programs in strwork/ are importable: make(variant) returns a function that
runs one iteration and returns a check value; run as a script, each runs
ITERATIONS iterations and prints the check and its time.

    python strwork/jinja_page.py [esc|noesc]
"""
import sys
import time

import jinja2

from pagedata import SITE, orders, posts

ITERATIONS = 20

TEMPLATES = {
    'base.html': '''<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{% block title %}{{ site.name }}{% endblock %}</title>
<link rel="stylesheet" href="{{ site.static }}/main.css"></head>
<body class="{{ body_class|default('page') }}">
<nav>{% for link in site.nav %}<a href="{{ link.url }}"{% if link.url == current %} class="active"{% endif %}>{{ link.title }}</a>{% endfor %}</nav>
<main>{% block content %}{% endblock %}</main>
<footer>&copy; {{ site.year }} {{ site.name }} &middot; {{ site.tagline|truncate(40) }}</footer>
</body></html>
''',
    'macros.html': '''{% macro money(v, cur='GBP') -%}
<span class="money {{ 'neg' if v < 0 else 'pos' }}">{{ '%.2f'|format(v) }} {{ cur }}</span>
{%- endmacro %}
{% macro badge(status) -%}
<span class="badge badge-{{ status|lower }}">{{ status|capitalize }}</span>
{%- endmacro %}
''',
    'row.html': '''<tr id="o{{ order.id }}" class="{{ 'odd' if order.id is odd else 'even' }}">
<td>{{ order.id }}</td><td><a href="/customers/{{ order.customer.id }}">{{ order.customer.name }}</a></td>
<td>{{ order['email']|lower }}</td><td>{{ order.date }}</td><td>{{ m.badge(order.status) }}</td>
<td>{{ order['items']|length }}</td><td>{{ m.money(order.total, order.currency) }}</td>
<td>{{ order.note|default('', true)|truncate(30) }}</td><td>{{ order.tags|join(', ') }}</td></tr>
''',
    'table.html': '''{% extends 'base.html' %}{% import 'macros.html' as m %}
{% block title %}Orders &ndash; {{ super() }}{% endblock %}
{% block content %}
<h1>{{ heading|title }}</h1>
<table class="orders"><thead><tr>{% for h in headers %}<th>{{ h }}</th>{% endfor %}</tr></thead>
<tbody>
{% for order in orders %}{% include 'row.html' %}{% endfor %}
</tbody></table>
<p>{{ orders|length }} orders, total {{ m.money(orders|sum(attribute='total')) }}</p>
{% endblock %}
''',
    'blog.html': '''{% extends 'base.html' %}
{% block content %}
{% for post in posts %}
<article id="post-{{ post.id }}">
<h2><a href="{{ post.url }}">{{ post.title }}</a></h2>
<p class="meta">by <a href="/u/{{ post.author.slug }}">{{ post.author.name }}</a> on {{ post.date }}
{% if post.tags %} in {% for tag in post.tags %}<a class="tag" href="/t/{{ tag }}">#{{ tag }}</a>{% if not loop.last %}, {% endif %}{% endfor %}{% endif %}</p>
<div class="body">{% for para in post.body %}<p>{{ para }}</p>
{% endfor %}</div>
{% if post.comments %}<section class="comments"><h3>{{ post.comments|length }} comment{{ 's' if post.comments|length != 1 }}</h3>
<ul>{% for c in post.comments %}<li class="{{ 'reply' if c.parent else 'top' }}"><b>{{ c.who }}</b> {{ c.when }}: {{ c.text }}
{% if c.likes > 0 %}<span class="likes">{{ c.likes }} like{{ 's' if c.likes != 1 }}</span>{% endif %}</li>
{% endfor %}</ul></section>{% endif %}
</article>
{% endfor %}
{% endblock %}
''',
}


def make(variant='esc'):
    env = jinja2.Environment(loader=jinja2.DictLoader(TEMPLATES), autoescape=(variant == 'esc'))
    table = env.get_template('table.html')
    blog = env.get_template('blog.html')
    rows = orders(2000)
    ps = posts(150)
    headers = ['Order', 'Customer', 'Email', 'Date', 'Status', 'Items', 'Total', 'Note', 'Tags']

    def run():
        a = table.render(site=SITE, current='/orders', heading='recent orders', headers=headers,
                         orders=rows)
        b = blog.render(site=SITE, current='/blog', body_class='blog', posts=ps)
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
