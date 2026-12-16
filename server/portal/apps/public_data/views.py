import json
import logging
import mimetypes
import posixpath
from urllib.parse import quote, urlsplit

import requests
from django.conf import settings
from django.core.cache import cache
from django.http import (
    Http404,
    HttpResponse,
    HttpResponsePermanentRedirect,
    HttpResponseRedirect,
    StreamingHttpResponse,
)
from django.urls import reverse
from django.utils.http import content_disposition_header
from django.views.generic.base import TemplateView, View

from portal.apps.public_data.links import get_landing_page_url, get_publication_origin, get_published_web_url
from portal.apps.public_data.schema_org import (
    CROISSANT_1_1_MEDIA_TYPE,
    dumps_json_ld,
    get_citation_context,
    get_schema_org_json,
    get_unique_publication_file_objs,
)
from portal.apps.public_data.sitemap import SITEMAP_CACHE_SECONDS, build_sitemap_entries, render_sitemap
from portal.apps.publications.models import Publication
from portal.apps.publications.utils import (
    get_archive_zip_path,
    get_landing_namespace,
    get_published_system_id,
    get_published_workspace_id,
    get_publisher_name,
)

logger = logging.getLogger(__name__)

# Relay chunk size: files can be multiple GB, and tapipy's getContents would buffer the whole file.
_FILE_STREAM_CHUNK_SIZE = 64 * 1024

# Only these display inline; anything else (HTML, SVG, XML could run script on our origin) is an octet-stream download.
_INLINE_FILE_CONTENT_TYPES = frozenset(
    {
        "application/pdf",
        "image/gif",
        "image/jpeg",
        "image/png",
        "image/webp",
        "text/csv",
        "text/plain",
        "text/tab-separated-values",
    }
)


class IndexView(TemplateView):
    """
    Main workbench view.
    """

    template_name = "portal/apps/workbench/index.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        project_id = kwargs.get("project_id")
        if project_id:
            try:
                pub = Publication.objects.get(project_id=project_id)
                revision = kwargs.get("revision")
                # A newer version was never published (republishes become current after transfer).
                if revision is not None and int(revision) > pub.version:
                    raise Http404(f"Publication {project_id} has no version {revision}")
                if not pub.is_published:
                    # Withdrawn: the DOI still resolves here (DataCite expects a tombstone, not a 404), noindex.
                    logger.info(f"Publication {project_id} is unpublished; serving it without metadata.")
                    context["noindex_publication"] = True
                elif not pub.is_indexable:
                    # Mid first publish: served like a withdrawn one until publish_publication_doi makes it indexable.
                    logger.info(f"Publication {project_id} isn't indexable yet; serving it without metadata.")
                    context["noindex_publication"] = True
                else:
                    # get() 301s older `vN` links to the current version; logged since a stale link is in use.
                    if revision is not None and int(revision) != pub.version:
                        logger.warning(
                            f"Publication {project_id} was requested at revision {revision}, but "
                            f"its current version is {pub.version}; redirecting to the current version."
                        )
                    citation_context, schema_org_json, _ = get_citation_context(pub, self.request)
                    context["schema_org_json"] = dumps_json_ld(schema_org_json)
                    context["citation_context"] = citation_context
                    context["publisher"] = get_publisher_name()
                    # The JSON-LD `url`, so canonical/og:url match it whatever the request's host or version.
                    context["canonical_url"] = schema_org_json.get("url")
                    entity = citation_context["entities"][0]
                    context.update(_get_page_meta(entity["title"], entity["description"]))
            except Publication.DoesNotExist:
                # A real 404, not a soft 404 (app shell at 200), which Google discourages.
                raise Http404(f"No publication found for project {project_id}")
            except Http404:
                raise
            except Exception as e:
                logger.exception(f"Failed to build meta tags for project {project_id}: {e}")
        elif self._is_catalog_page():
            # Indexable even when empty, since the sitemap always lists it.
            context["catalog_page"] = True
            context["catalog_datasets"] = _get_catalog_datasets(self.request)
            context["publisher"] = get_publisher_name()
            context["canonical_url"] = f"{get_publication_origin(self.request)}{self.request.path}"
            context.update(
                _get_page_meta("Published datasets", f"Browse the research datasets published by {_get_site_name()}.")
            )
        context["setup_complete"] = (
            False if self.request.user.is_anonymous else self.request.user.profile.setup_complete
        )
        context["DEBUG"] = settings.DEBUG
        return context

    def get(self, request, *args, **kwargs):
        context = self.get_context_data(**kwargs)
        canonical_url = context.get("canonical_url")
        if canonical_url:
            # 301 trailing-slash, other-version and /public-data/ forms to the canonical path so crawlers see one
            # URL. Only the path changes; the host stays the request's (see get_publication_origin).
            canonical_path = urlsplit(canonical_url).path
            if request.path != canonical_path:
                query = request.META.get("QUERY_STRING")
                return HttpResponsePermanentRedirect(f"{canonical_path}?{query}" if query else canonical_path)
        return self.render_to_response(context)

    def dispatch(self, request, *args, **kwargs):
        return super().dispatch(request, *args, **kwargs)

    def _is_catalog_page(self):
        """Whether this is the catalog page: the `publications` mount root, when landing pages are canonical there
        (DPMP). It's `includedInDataCatalog.url`, so it's indexable. Elsewhere the root is the app shell.
        """

        return get_landing_namespace() == "publications" and self.request.path == reverse("publications:index_fallback")


def _get_site_name():
    """The name landing and catalog pages carry: the publisher, else the portal namespace."""

    return get_publisher_name() or settings.PORTAL_NAMESPACE


def _get_page_meta(title, description):
    """Context for a landing or catalog page's <title>, descriptions and og:site_name, which name the publisher."""

    site_name = _get_site_name()
    return {"site_name": site_name, "page_title": f"{title} | {site_name}", "page_description": description}


def _get_catalog_datasets(request):
    """Title and URL of every published, indexable dataset, newest first, for the catalog page. Same set as the
    sitemap, except publications with broken metadata are still linked (harmless; their pages are noindex).
    Reads only titles.
    """

    publications = (
        Publication.objects.filter(is_published=True, is_indexable=True)
        .order_by("-created", "project_id")
        .values_list("project_id", "version", "value__title")
    )
    return [
        {"title": title, "url": get_landing_page_url(project_id, version, request)}
        for project_id, version, title in publications
        if isinstance(title, str) and title.strip()
    ]


def _is_publication_file_path(pub, path):
    """Whether `path` is a file this publication declares (a file object or a path inside a directory object).
    Rejects undeclared files, directory paths themselves, and empty/`.`/`..` segments.
    """

    if any(segment in ("", ".", "..") for segment in path.split("/")):
        return False
    for file_obj in get_unique_publication_file_objs(pub):
        file_obj_path = file_obj["path"].strip("/")
        if file_obj.get("type") == "file" and path == file_obj_path:
            return True
        if file_obj.get("type") == "dir" and path.startswith(f"{file_obj_path}/"):
            return True
    return False


def _stream_published_file(system, path):
    """Stream a published file from Tapis so crawlers get the file itself. Used only without a
    PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL mirror, as it holds a uWSGI worker for the whole download.

    TapisFilesView's `download` returns a JSON-wrapped postit for the SPA, which crawlers can't follow. Uses the
    service account, as TapisFilesView does for anonymous reads of published systems.
    """

    try:
        upstream = requests.get(
            f"{settings.TAPIS_TENANT_BASEURL}/v3/files/content/{system}/{quote(path)}",
            headers={"X-Tapis-Token": settings.TAPIS_ADMIN_JWT},
            stream=True,
            timeout=(10, 60),
        )
    except requests.RequestException:
        logger.exception(f"Failed to reach Tapis for published file {system}/{path}")
        return HttpResponse(status=502)

    if not upstream.ok:
        upstream.close()
        # 404: missing path; 400: a directory. Neither is a servable file.
        if upstream.status_code in (400, 404):
            raise Http404(f"No published file at {system}/{path}")
        logger.error(f"Tapis returned {upstream.status_code} for published file {system}/{path}")
        return HttpResponse(status=502)

    def body():
        try:
            yield from upstream.iter_content(chunk_size=_FILE_STREAM_CHUNK_SIZE)
        finally:
            upstream.close()

    file_name = posixpath.basename(path)
    content_type, _ = mimetypes.guess_type(file_name)
    inline = content_type in _INLINE_FILE_CONTENT_TYPES
    response = StreamingHttpResponse(body(), content_type=content_type if inline else "application/octet-stream")
    response["Content-Disposition"] = content_disposition_header(not inline, file_name)
    # Author-supplied files mustn't run script as the portal. PDFs are exempt: browsers won't open them sandboxed,
    # and their script runs in the viewer.
    if content_type != "application/pdf":
        response["Content-Security-Policy"] = "sandbox"
    if upstream.headers.get("Content-Length"):
        response["Content-Length"] = upstream.headers["Content-Length"]
    return response


class PublishedDatasetsMountMixin:
    """301 file, cover image, ZIP and Croissant routes from the other public_data mount to
    get_landing_namespace()'s, as IndexView.get does for landing pages. Keeps the query string.
    """

    def dispatch(self, request, *args, **kwargs):
        match = request.resolver_match
        namespace = get_landing_namespace()
        if match and match.namespace != namespace:
            path = reverse(f"{namespace}:{match.url_name}", kwargs=kwargs)
            query = request.META.get("QUERY_STRING")
            return HttpResponsePermanentRedirect(f"{path}?{query}" if query else path)
        return super().dispatch(request, *args, **kwargs)


class PublicationFileDownloadView(PublishedDatasetsMountMixin, View):
    """Serve a published file (current version) beside its landing page, since Scholar requires citation_pdf_url
    in the landing page's subdirectory and consumers of citation_pdf_url/`contentUrl` expect the file itself (see
    _stream_published_file).

    With PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL, redirects (302) to the web mirror, which handles byte ranges and
    large files; otherwise relays from Tapis. PDFs are always relayed: Scholar may not follow cross-host redirects,
    and papers are small.

    Only declared paths are served (_is_publication_file_path), checked before any redirect or Tapis call, so the
    route can't expose undeclared files or forward guessed URLs. Withdrawn publications serve nothing.
    """

    def get(self, request, project_id, path):
        pub = Publication.objects.filter(project_id=project_id, is_published=True).first()
        if pub is None:
            raise Http404(f"No publication found for project {project_id}")
        if not _is_publication_file_path(pub, path):
            raise Http404(f"Publication {project_id} has no file at {path}")
        content_type, _ = mimetypes.guess_type(posixpath.basename(path))
        if content_type != "application/pdf":
            web_url = get_published_web_url(f"{get_published_workspace_id(project_id, pub.version)}/{path}")
            if web_url:
                return HttpResponseRedirect(web_url)
        # Publication.version only advances once the files are in place, so this system holds them.
        return _stream_published_file(get_published_system_id(project_id, pub.version), path)


class PublicationCoverImageView(PublishedDatasetsMountMixin, View):
    """Serve the cover image for og:image/twitter:image. It lives on the shared
    PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME system, hence its own route; the path comes from the stored
    publication, not the URL, so nothing else there is reachable. Redirects to the web mirror when configured
    (rootDir is the mirror's root). Withdrawn publications have none.
    """

    def get(self, request, project_id):
        root_system = settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME
        pub = Publication.objects.filter(project_id=project_id, is_published=True).first()
        cover_image_path = ((pub.value.get("coverImage") if pub else None) or "").lstrip("/")
        if not root_system or not cover_image_path:
            raise Http404(f"No cover image for publication {project_id}")
        web_url = get_published_web_url(cover_image_path)
        if web_url:
            return HttpResponseRedirect(web_url)
        return _stream_published_file(root_system, cover_image_path)


class PublicationArchiveView(PublishedDatasetsMountMixin, View):
    """Redirect to the current version's ZIP on the web mirror (never relayed: tens of GB). 404s without a mirror,
    for a withdrawn publication, or until its sha256 is stored (written only once the ZIP is complete).
    """

    def get(self, request, project_id):
        pub = Publication.objects.filter(project_id=project_id, is_published=True).first()
        web_url = (
            get_published_web_url(get_archive_zip_path(get_published_workspace_id(project_id, pub.version)))
            if pub and pub.archive_sha256
            else None
        )
        if not web_url:
            raise Http404(f"No archive for publication {project_id}")
        return HttpResponseRedirect(web_url)


class PublicationCroissantView(PublishedDatasetsMountMixin, View):
    """Serve the Croissant JSON-LD as application/ld+json with the 1.1 profile: the landing page's document plus
    directory FileSets and every file past LANDING_PAGE_MAX_FILE_OBJECTS. Croissant tools load JSON-LD from a URL,
    not from HTML.

    Served only when the landing page has JSON-LD (published, indexable, buildable) and it claims `conformsTo`;
    otherwise 404, and the page doesn't link it. CORS is open: it describes a public dataset.
    """

    def get(self, request, project_id):
        pub = Publication.objects.filter(project_id=project_id, is_published=True, is_indexable=True).first()
        if pub is None:
            raise Http404(f"No published dataset for project {project_id}")
        try:
            schema_org_json = get_schema_org_json(pub, project_id, request, file_sets=True)
        except Exception as e:
            logger.exception(f"Failed to build the Croissant JSON-LD for project {project_id}: {e}")
            raise Http404(f"No Croissant metadata for project {project_id}") from e
        if "conformsTo" not in schema_org_json:
            raise Http404(f"Publication {project_id}'s metadata doesn't conform to Croissant")
        response = HttpResponse(json.dumps(schema_org_json), content_type=CROISSANT_1_1_MEDIA_TYPE)
        response["Access-Control-Allow-Origin"] = "*"
        return response


class PublicationSubpathNotFoundView(View):
    """404 for unrouted paths under a publication id, instead of the app shell's 200."""

    def get(self, request, *args, **kwargs):
        raise Http404(f"Nothing is published at {request.path}")


class SitemapView(View):
    """XML sitemap of the catalog page (DPMP) and every indexable landing page, as Google Dataset Search
    recommends. Broken-metadata publications render noindex, so they're omitted.

    Hand-rolled because django.contrib.sitemaps uses one Site; each <loc> here is get_landing_page_url's canonical
    URL. Up to SITEMAP_MAX_URLS it's one <urlset>, else a <sitemapindex> of sitemap-N.xml files. With nothing to
    list it 404s (an empty <urlset> is invalid).

    Entries are cached per origin for SITEMAP_CACHE_SECONDS so the index and its files agree; cache failures are
    skipped, not fatal.
    """

    def get(self, request, *args, page=None, **kwargs):
        entries = self._get_entries(request)
        if not entries:
            raise Http404("No published datasets to list.")
        return HttpResponse(render_sitemap(request, entries, page), content_type="application/xml")

    def _get_entries(self, request):
        # v2: entries hold datetimes.
        cache_key = f"public_data:sitemap_entries:v2:{get_publication_origin(request)}"
        try:
            entries = cache.get(cache_key)
        except Exception:
            logger.warning("Sitemap cache read failed; building the sitemap uncached.", exc_info=True)
            entries = None
        if entries is None:
            entries = build_sitemap_entries(request)
            try:
                cache.set(cache_key, entries, SITEMAP_CACHE_SECONDS)
            except Exception:
                logger.warning("Sitemap cache write failed.", exc_info=True)
        return entries
