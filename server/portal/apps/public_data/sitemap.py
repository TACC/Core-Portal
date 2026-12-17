"""The published-datasets XML sitemap served by SitemapView: which pages it lists, and the documents listing them."""

import logging

from django.utils.html import escape

from portal.apps.public_data.links import get_catalog_url, get_landing_page_url
from portal.apps.public_data.schema_org import get_citation_context
from portal.apps.publications.models import Publication
from portal.apps.publications.utils import get_landing_namespace

logger = logging.getLogger(__name__)

# Sitemap entry cache lifetime; publishes and withdrawals appear within it.
SITEMAP_CACHE_SECONDS = 5 * 60

_SITEMAP_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"


def build_sitemap_entries(request):
    """(escaped <loc>, <lastmod> or None) for the catalog page and each indexable publication."""

    entries = []
    if get_landing_namespace() == "publications":
        # No <lastmod>: withdrawals change it but aren't recorded.
        entries.append((escape(get_catalog_url(request)), None))

    publications = Publication.objects.filter(is_published=True, is_indexable=True).order_by("project_id")
    for pub in publications:
        try:
            get_citation_context(pub, request)
        except Exception:
            logger.exception(
                f"Sitemap omitted publication {pub.project_id}: its landing-page metadata failed "
                "to build, so the page renders noindex with no JSON-LD. Fix the publication's "
                "metadata to restore it to search."
            )
            continue
        loc = escape(get_landing_page_url(pub.project_id, pub.version, request))
        entries.append((loc, pub.last_updated or pub.created))
    return entries


def render_sitemap(entries):
    """Sitemap XML: one <urlset> of `entries`."""

    urls = []
    for loc, lastmod in entries:
        lastmod_tag = f"\n    <lastmod>{lastmod.isoformat(timespec='seconds')}</lastmod>" if lastmod else ""
        urls.append(f"  <url>\n    <loc>{loc}</loc>{lastmod_tag}\n  </url>\n")
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="{_SITEMAP_NAMESPACE}">\n{"".join(urls)}</urlset>\n'
