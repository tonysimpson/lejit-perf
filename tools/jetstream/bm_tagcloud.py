"""
A tag cloud made from JSON: a 147 KB JSON list of 2500 tags and their popularities is
checked as json.js's parseJSON does (three regexp replaces and a regexp test), parsed, walked
to turn each popularity into its log2, sorted by tag and written out as HTML links by string
concatenation. One iteration makes the cloud eight times (JetStream's makes it four, about
35 ms on CPython 3.10).

Python port of JetStream 3's tagcloud-SP (workloads/SunSpider/tagcloud.js), from SunSpider by
Apple Inc., with parseJSON from Douglas Crockford's json.js (public domain); licence in
licenses/tagcloud.txt. The JSON (a string literal in the original) is in tagcloud_data/. The
original parses it with eval; here json.loads does. json.js's serialisers, unused, are left out.
The regexps spell out JS's `.` and `\\s`, which match a little differently from Python's.
The cloud is node's but for a few font sizes' last digits (23 of 2500 on glibc), from the
C library's log and V8's differing by an ulp; the original only checks its length.
"""

import json
import math
import os
import re

import pyperf

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'tagcloud_data', 'tags.json')

JS_WS = '\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff'
ESCAPE_RE = re.compile(r'\\[^\n\r\u2028\u2029]')
TOKEN_RE = re.compile(r'"[^"\\\n\r]*"|true|false|null|-?\d+(?:\.\d*)?(:?[eE][+\-]?\d+)?', re.A)
OPEN_RE = re.compile('(?:^|:|,)(?:[' + JS_WS + r']*\[)+')
VALID_RE = re.compile(r'^[\],:{}' + JS_WS + r']*\Z')


def js_number_string(x):
    """JS's String(x) of a double in the range used here"""
    if x == int(x):
        return str(int(x))
    return repr(x)


def parse_json(text, filter=None):
    def walk(k, v):
        if v and isinstance(v, (dict, list)):
            for i in (v if isinstance(v, dict) else range(len(v))):
                n = walk(i, v[i])
                if n is not None:
                    v[i] = n
        return filter(k, v)

    if VALID_RE.match(OPEN_RE.sub('', TOKEN_RE.sub(']', ESCAPE_RE.sub('@', text)))):
        j = json.loads(text)
        return walk('', j) if callable(filter) else j
    raise SyntaxError('parseJSON')


def make_tag_cloud(tag_info):
    output = '<div class="tagCloud" style="width: 100%">'

    tag_info.sort(key=lambda info: info["tag"])

    for info in tag_info:
        tag = info["tag"]

        validates = True
        for ch in tag:
            ch = ord(ch)
            if ch < 0x20 or ch >= 0x7f:
                validates = False
                break
        if not validates:
            continue

        url = "http://example.com/tag/" + tag.replace(" ", "", 1).lower()
        popularity = info["popularity"]
        color = 'rgb(' + str(math.floor(255 * (popularity - 12) / 20)) + ', 0, 255)'
        output += (' <a href="' + url + '" style="font-size: ' + js_number_string(popularity) +
                   'px; color: ' + color + '">' + tag + '</a> \n')

    output += '</div>'
    output.replace(" ", "&nbsp;", 1)  # the original drops the result too

    return output


LOG2 = math.log(2)


def popularity_filter(a, b):
    if a == "popularity":
        return math.log(b) / LOG2
    return b


def run(tag_info_json):
    tag_info = parse_json(tag_info_json, popularity_filter)
    tagcloud = make_tag_cloud(tag_info)
    expected_min_length = 315000
    if len(tagcloud) < expected_min_length:
        raise AssertionError("ERROR: bad result: expected length at least %d but got %d"
                             % (expected_min_length, len(tagcloud)))
    return tagcloud


def run_one_iteration(tag_info_json):
    return [run(tag_info_json) for _ in range(8)]


def check(clouds):
    # run() checked each is at least 315000 long, as the original does; and all 2500 tags are in
    for cloud in clouds:
        assert cloud.count(' <a href="') == 2500, cloud.count(' <a href="')


def bench(loops, tag_info_json):
    t = pyperf.perf_counter()
    for _ in range(loops):
        result = run_one_iteration(tag_info_json)
        check(result)
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    with open(DATA, encoding='ascii') as f:
        tag_info_json = f.read()
    runner = pyperf.Runner()
    runner.metadata['description'] = 'JetStream 3 tagcloud-SP: JSON tags to an HTML tag cloud'
    runner.bench_time_func('tagcloud', bench, tag_info_json)
