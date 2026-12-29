#!/usr/bin/env python3
"""Post-build checks over dist/. Expected pages come from the sources, never hardcoded.

Usage: python3 tools/check_build.py   (after `astro build`)
"""
import json
import posixpath
import re
import sys
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent
SITE_HOSTS = {'www.piedresyarena.com', 'piedresyarena.com'}
SITEMAP_LOC = '{http://www.sitemaps.org/schemas/sitemap/0.9}loc'
SHORTCODES = ('[button', '[caption', '[tabs', '[easingslider', '[imagetab')


class Page(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.lang = self.refresh = self.canonical = self.robots = None
        self.title = False
        self.urls, self.imgs = [], []
        self.bare_imgs = []  # src of the <img>s in the text (.prose) without alt text
        self.figure_imgs, self.caption = [], None  # (src, alt) of the <img>s in the open <figure>; text of its open <figcaption>
        self.repeated_alts = []  # src of the <img>s whose alt text is just their caption
        self.links = []  # hrefs to follow, without the hreflang ones (switcher and alternates)
        self.ids, self.fragments = set(), []  # id attributes; targets of the links within the page (href="#x")
        self.alternates, self.switcher = {}, None  # hreflang -> href of <link rel=alternate>; <a hreflang> href
        self.blocks, self.embeds, self.nested_embeds = [], [], 0  # classes of the open <div>s and <article>s, iframes per .embed
        self.feed(text)

    def handle_endtag(self, tag):
        if tag in ('div', 'article') and self.blocks:
            self.blocks.pop()
        elif tag == 'figcaption' and self.caption is not None:
            caption = self.caption.strip().lower()
            self.repeated_alts += [src for src, alt in self.figure_imgs if caption and alt.strip().lower() == caption]
            self.caption = None

    def handle_data(self, data):
        if self.caption is not None:
            self.caption += data

    def inside(self, cls):
        return any(cls in classes for classes in self.blocks)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'html':
            self.lang = a.get('lang')
        elif tag == 'title':
            self.title = True
        elif tag == 'meta' and a.get('http-equiv') == 'refresh':
            self.refresh = a.get('content', '').split('url=', 1)[-1]
        elif tag == 'link' and a.get('rel') == 'canonical':
            self.canonical = a.get('href')
        elif tag == 'meta' and a.get('name') == 'robots':
            self.robots = a.get('content')
        if a.get('id'):
            self.ids.add(a['id'])
        if (a.get('href') or '').startswith('#') and len(a['href']) > 1:
            self.fragments.append(a['href'][1:])
        if 'hreflang' in a:
            if tag == 'a':
                self.switcher = a.get('href')
            else:
                self.alternates[a['hreflang']] = a.get('href')
        elif a.get('href'):
            self.links.append(a['href'])
        if a.get('data-trips'):  # the home map: trip and stage links built in the browser
            urls = [u for trip in json.loads(a['data-trips']) for u in [trip['url']] + [s['url'] for s in trip['stages']]]
            self.links += urls
            self.urls += urls
        if tag in ('div', 'article'):
            classes = (a.get('class') or '').split()
            if 'embed' in classes:
                self.nested_embeds += self.inside('embed')
                self.embeds.append(0)
            self.blocks.append(classes)
        elif tag == 'iframe' and self.inside('embed'):
            self.embeds[-1] += 1
        if tag == 'figure':
            self.figure_imgs = []
        elif tag == 'figcaption':
            self.caption = ''
        if tag == 'img':
            self.imgs.append(a.get('src') or '')
            self.figure_imgs.append((a.get('src') or '', a.get('alt') or ''))
            if self.inside('prose') and not (a.get('alt') or '').strip():
                self.bare_imgs.append(a.get('src') or '')
        for key in ('href', 'src'):
            if a.get(key):
                self.urls.append(a[key])
        if a.get('srcset'):
            self.urls += [c.split()[0] for c in a['srcset'].split(',') if c.strip()]


def target(dist, path):
    """dist file served for an internal URL path, or None."""
    p = dist / unquote(path).lstrip('/')
    if p.is_file():
        return p
    return p / 'index.html' if (p / 'index.html').is_file() else None


def internal(dist, url, f):
    """Normalised URL path of an internal URL found in dist file f, or None for external ones."""
    u = urlsplit(url)
    if not u.path or ((u.scheme or u.netloc) and u.netloc not in SITE_HOSTS):
        return None
    path = u.path if u.path.startswith('/') else '/' + str(f.parent.relative_to(dist) / u.path)
    norm = posixpath.normpath(path)
    return norm + '/' if path.endswith('/') and norm != '/' else norm


def sitemap_locs(f):
    """<loc> texts of the sitemap (or sitemap index) file f, or None if it is not valid XML."""
    try:
        return [loc.text for loc in ET.parse(f).iter(SITEMAP_LOC)]
    except ET.ParseError:
        return None


def english_public(i18n_path):
    """Value of `englishPublic` in src/i18n/index.ts."""
    m = re.search(r'^export const englishPublic = (true|false);', i18n_path.read_text(), re.M)
    if not m:
        sys.exit(f'englishPublic not found in {i18n_path}')
    return m[1] == 'true'


def check(dist: Path, content: Path, public: bool) -> list[str]:
    """Errors in the built site `dist`, built from `content` (src/content, with src/redirects.json next to it).
    Prints a one-line summary."""
    stages_es, stages_en = content / 'stages' / 'es', content / 'stages' / 'en'
    errors = []

    expected = ['/', '/sobre-mi/', '/en/', '/en/about/']
    trips = re.findall(r'^- id: "?([^"\n]+)"?$', (content / 'trips.yaml').read_text(), re.M)
    for prefix, stages in (('/viajes', stages_es), ('/en/trips', stages_en)):
        expected += [f'{prefix}/{t}/' for t in trips if any((stages / t).glob('*/index.md'))]  # trips without stages get no page
        expected += [f'{prefix}/{p.parent.parent.name}/{p.parent.name}/' for p in stages.glob('*/*/index.md')]
    errors += [f'missing page {p}' for p in expected if not target(dist, p)]

    redirects = json.loads((content.parent / 'redirects.json').read_text())
    redirect_files = set()
    for old, new in redirects.items():
        f = target(dist, old)
        if not f:
            errors.append(f'missing redirect page {old}')
            continue
        redirect_files.add(f)
        dest = Page(f.read_text()).refresh
        if dest != new or not target(dist, new):
            errors.append(f'redirect {old} -> {dest!r}, expected existing {new}')

    if public:
        translated = {re.search(r'^translationKey: "?([^"\n]+)"?$', p.read_text(), re.M)[1] for p in stages_en.glob('*/*/index.md')}
        errors += [f'no English version of stage {k}' for k in sorted({f'{p.parent.parent.name}/{p.parent.name}' for p in stages_es.glob('*/*/index.md')} - translated)]

    pages = [p for p in dist.rglob('*.html') if p not in redirect_files]
    parsed = {}  # URL path -> Page
    for f in pages:
        rel = '/' + str(f.relative_to(dist))
        text = f.read_text()
        page = parsed[rel.removesuffix('index.html')] = Page(text)
        english = rel.startswith('/en/')
        if page.lang != ('en' if english else 'es'):
            errors.append(f'{rel}: lang={page.lang!r}')
        if english and not public and page.robots != 'noindex':
            errors.append(f'{rel}: not noindex while English is hidden')
        if not public and (page.alternates or page.switcher):
            errors.append(f'{rel}: hreflang while English is hidden')
        if english:
            for url in page.links:
                path = internal(dist, url, f)
                dest = path and target(dist, path)
                if dest and dest.suffix == '.html' and not path.startswith('/en/'):
                    errors.append(f'{rel}: link out of English {url}')
        if not page.title:
            errors.append(f'{rel}: no <title>')
        if not page.canonical and rel != '/404.html':
            errors.append(f'{rel}: no canonical link')
        errors += [f'{rel}: leftover {s}' for s in SHORTCODES if s in text]
        if page.nested_embeds:
            errors.append(f'{rel}: .embed nested inside another .embed')
        errors += [f'{rel}: .embed with {n} iframes' for n in page.embeds if n != 1]
        if '![' in text:
            errors.append(f'{rel}: literal ![')
        errors += [f'{rel}: image not optimized: {src}' for src in page.imgs if not src.startswith('/_astro/')]
        errors += [f'{rel}: photo without alt text: {src}' for src in page.bare_imgs]
        errors += [f'{rel}: alt text repeats the caption: {src}' for src in page.repeated_alts]
        errors += [f'{rel}: link to missing #{x}' for x in page.fragments if x not in page.ids]
        for url in page.urls:
            path = internal(dist, url, f)
            if path and not target(dist, path):
                errors.append(f'{rel}: broken link {url}')

    # Public: every page but the 404 exists in both languages. Both versions name each other the same way,
    # and the switcher goes to the other one.
    for path, page in parsed.items():
        if not public or path == '/404.html':
            continue
        if not page.alternates and not page.switcher:
            errors.append(f'{path}: no hreflang alternates or switcher')
            continue
        own, other = ('en', 'es') if path.startswith('/en/') else ('es', 'en')
        alt = {l: urlsplit(u).path for l, u in page.alternates.items()}
        back = parsed.get(alt.get(other))
        if alt.get(own) != path or not back or {l: urlsplit(u).path for l, u in back.alternates.items()} != alt:
            errors.append(f'{path}: hreflang alternates not symmetrical: {page.alternates}')
        elif alt.get('x-default') != alt['es']:
            errors.append(f'{path}: x-default is not the Spanish page')
        if not page.switcher or urlsplit(page.switcher).path != alt.get(other):
            errors.append(f'{path}: switcher {page.switcher!r} does not match hreflang {other}')

    # Sitemap: the index and its sitemaps exist, and they list exactly the content pages (no redirects, no 404).
    index, listed = dist / 'sitemap-index.xml', set()
    if not index.is_file():
        errors.append('sitemap: no /sitemap-index.xml')
    elif (entries := sitemap_locs(index)) is None:
        errors.append('sitemap: /sitemap-index.xml is not valid XML')
    else:
        for entry in entries:
            u = urlsplit(entry)
            sitemap = u.netloc in SITE_HOSTS and target(dist, u.path)
            if not sitemap:
                errors.append(f'sitemap: index lists {entry}, which does not exist')
                continue
            locs = sitemap_locs(sitemap)
            if locs is None:
                errors.append(f'sitemap: /{sitemap.relative_to(dist)} is not valid XML')
                continue
            for loc in locs:
                u = urlsplit(loc)
                if u.netloc not in SITE_HOSTS or not target(dist, u.path):
                    errors.append(f'sitemap: {loc} is not a built page on the site')
                listed.add(unquote(u.path))
        content_pages = set(parsed) - {'/404.html'}
        errors += [f'sitemap: missing {p}' for p in sorted(content_pages - listed)]
        errors += [f'sitemap: lists {p}, which is not a content page' for p in sorted(listed - content_pages)]

    print(f'Checked {len(pages)} pages, {len(redirects)} redirects, {len(expected)} expected pages, {len(listed)} sitemap URLs.')
    return errors


def main():
    dist = ROOT / 'dist'
    if not dist.is_dir():
        sys.exit('dist/ not found: run `astro build` first')
    errors = check(dist, ROOT / 'src' / 'content', english_public(ROOT / 'src' / 'i18n' / 'index.ts'))
    for e in errors:
        print(f'  {e}')
    sys.exit(1 if errors else 0)


if __name__ == '__main__':
    main()
