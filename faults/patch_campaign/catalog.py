"""Resolve the update patches in `faults/change_induced/astronomy_shop/` into runnable campaign steps.

The services a patch touches are **parsed from the problem document's own metadata header**, not
restated here, so this cannot drift from `faults/change_induced/` the way a second copy of the table would.
Only two things live here that the documents do not carry: the build anchors, which are build
verification data rather than problem design, and the one runtime override the corpus documents as
part of its defect.
"""

import re
from dataclasses import dataclass
from pathlib import Path

from .errors import CatalogError

REPO_ROOT = Path(__file__).resolve().parents[2]
PATCH_DIR = REPO_ROOT / "faults" / "change_induced" / "astronomy_shop"

_SERVICE_HEADER = re.compile(r"\*\*Service:\*\*\s*(?P<services>[^·\n]+)")
_SERVICE_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9-]*")
_SUBTYPE_HEADER = re.compile(r"\*\*subtype:\*\*\s*(?P<subtype>[^·\n]+)", re.IGNORECASE)
_CONFIGURATION_SUBTYPES = {
    "Configuration change",
    "Configuration sync",
    "Misconfiguration issue",
}
_CODE_BUG_SUBTYPES = {
    "Backward code compatibility",
    "Code change or buggy features",
    "Code dependency",
    "Datatype, validation, exception handling",
    "Flags and constants",
}

# A string that must be present inside the built image. Without it a build that silently dropped
# the patch reports success, and "the fault is unobservable" and "the patch never landed" become
# indistinguishable in the data. The historical authoring records report these strings as
# added by the patches and absent upstream; the current per-problem documents sit in PATCH_DIR.
ANCHORS: dict[str, dict[str, str]] = {
    "UPD-01": {"frontend": "PriceIntegrityError", "checkout": "order total audit failed"},
    "UPD-02": {"ad": "unfilled ad placement"},
    "UPD-03": {"payment": "not settled"},
    "UPD-04": {"frontend": "CartContractError"},
    "UPD-05": {"product-catalog": "PRODUCT_CATALOG_DB_QUERY_TIMEOUT"},
    "UPD-06": {"recommendation": "empty recommendation slate"},
    "UPD-07": {"quote": "refusing to quote", "frontend": "Ships at this rate per item on orders of"},
    "UPD-08": {"product-catalog": "PRODUCT_CATALOG_PAGE_SIZE"},
    "UPD-09": {"recommendation": "candidate pool too small"},
    "UPD-10": {"shipping": "no rate card entry for destination"},
    "UPD-11": {"product-reviews": "moderation filter unavailable"},
    "UPD-12": {"product-catalog": "refusing to serve an unpriced product"},
    "UPD-13": {"currency": "no published rate for currency"},
    "UPD-14": {"frontend": "RecommendationSlateEmpty"},
    "UPD-15": {"product-catalog": "has no resolvable image"},
    "UPD-16": {"cart": "written in an unknown format"},
    "UPD-17": {"frontend": "MalformedProductId"},
    "UPD-18": {"frontend": "RetiredAnonymousCart"},
    "UPD-19": {"ad": "Capping targeted ad response to the top"},
    "UPD-20": {"frontend": "UnpricedCurrency"},
    "UPD-21": {"recommendation": "Leading the recommendation row with featured product"},
    "UPD-22": {"product-catalog": "Matching product id case-insensitively"},
    "UPD-23": {"frontend": "service.release"},
    "UPD-24": {"frontend": "PRODUCT_CATALOG_DEADLINE_MS"},
    "UPD-25": {"cart": "cart rejected: a cart id must be a random"},
    "UPD-26": {"product-reviews": "ORDER BY created_at DESC"},
    "UPD-27": {"frontend": "STOREFRONT_FEATURES"},
    "UPD-28": {"recommendation": "RECOMMENDATION_ROW_WIDTH"},
    "UPD-29": {"ad": "app.ads.campaign"},
    "UPD-30": {"cart": "Storing cart as readable JSON for userId"},
    "UPD-31": {"ad": "app.ads.campaign_priority"},
    "UPD-32": {"product-catalog": "catalog lookup did not finish inside its budget"},
    "UPD-33": {"frontend": "http.request.detail"},
    "UPD-34": {"product-reviews": "app.product_reviews.initials"},
    "UPD-35": {"frontend": "http.route.version"},
    "UPD-36": {"product-reviews": "app.product_reviews.record"},
    "UPD-37": {"recommendation": "model_confidence"},
    "UPD-38": {"frontend": "http.request.locale.region"},
    "UPD-39": {"cart": "cart user id has no tenant prefix"},
    "UPD-40": {"ad": "ad session cohort requires session.id baggage"},
    "UPD-41": {"product-reviews": "app.product_reviews.score.source"},
    "UPD-42": {"product-reviews": "app.product_reviews.reviewed_at"},
    "UPD-43": {"frontend": "http.request.client.build"},
    "UPD-44": {"cart": "CART_DEFAULT_REGION is not configured"},
    "UPD-45": {"recommendation": "recommendation request has no user cohort"},
    "UPD-46": {"product-reviews": "app.product_reviews.scan.bound"},
    "UPD-47": {"cart": "app.cart.scan.bound"},
    "UPD-48": {"recommendation": "app.recommendation.preview_product"},
    "UPD-49": {"frontend": "http.frontend.origin.scheme"},
    "UPD-50": {"cart": "VALKEY_ADDR has no redis URI scheme"},
    "UPD-51": {"product-catalog": "catalog reload interval is not a Go duration"},
    "UPD-52": {"recommendation": "PRODUCT_CATALOG_ADDR has no URL host"},
    "UPD-53": {"ad": "app.ads.context.scan.bound"},
    "UPD-54": {"frontend": "frontend request does not accept application/json"},
    "UPD-55": {"recommendation": "app.recommendation.request.product_ids"},
    "UPD-56": {"ad": "app.ads.context.default"},
    "UPD-57": {"product-catalog": "catalog categories column is not a text array"},
    "UPD-58": {"frontend": "http.request.user_agent"},
    "UPD-59": {"product-reviews": "app.product_reviews.title"},
    "UPD-60": {"product-catalog": "catalog cache key cannot decode product id"},
    "UPD-61": {"frontend": "catalog launch promotion cannot bucket product"},
    "UPD-62": {"cart": "app.cart.primary_product"},
    "UPD-63": {"ad": "app.ads.rotation.offset"},
    "UPD-64": {"recommendation": "recommendation carousel cannot derive UUID rotation from source product"},
    "UPD-65": {"product-reviews": "review ranking cannot parse decimal score for product"},
    "UPD-66": {"cart": "cart bonus campaign cannot parse product id"},
    "UPD-67": {"ad": "ad daypart schedule cannot use category as time zone"},
    "UPD-68": {"frontend": "catalog responsive image cannot parse density suffix"},
    "UPD-69": {"product-catalog": "catalog structured copy cannot decode product description"},
    "UPD-70": {"product-reviews": "reviewer badge cannot derive email domain from handle"},
    "UPD-71": {"recommendation": "recommendation experiment cannot parse truncated correlation id as UUID"},
    "UPD-72": {"product-catalog": "catalog response clone cannot decode protobuf text as JSON"},
    "UPD-73": {"ad": "ad personalization cannot format legacy percent copy"},
    "UPD-74": {"recommendation": "recommendation seed alignment cannot pair request and result counts"},
    "UPD-75": {"cart": "cart bundle campaign cannot allocate more than one unit for product"},
    "UPD-76": {"product-reviews": "review sentiment cannot compare serialized score with numeric cutoff"},
    "UPD-77": {"frontend": "catalog description preview cannot use category"},
    "UPD-78": {"product-catalog": "catalog morning sale cannot load currency code"},
    "UPD-79": {"ad": "ad promotion badge cannot read discount before matching copy"},
    "UPD-80": {"recommendation": "recommendation exploration cannot seed shuffle from repeated product field"},
    "UPD-81": {"cart": "cart campaign cannot decode unpadded product token"},
    "UPD-82": {"product-reviews": "review histogram cannot index numeric buckets with serialized score"},
    "UPD-83": {"frontend": "catalog description highlighter cannot scan with a non-global matcher"},
    "UPD-84": {"frontend": "catalog category index cannot build entries from scalar categories"},
    "UPD-85": {"product-catalog": "catalog image metadata cannot open storefront asset"},
    "UPD-86": {"recommendation": "recommendation slate cache cannot hash repeated product field"},
    "UPD-87": {"ad": "ad frequency cap cannot update immutable impression map"},
    "UPD-88": {"product-reviews": "review preview cannot apply configured string width"},
    "UPD-89": {"cart": "cart campaign cannot decode product id"},
    "UPD-90": {"frontend": "catalog structured data cannot serialize bigint price"},
    "UPD-91": {"product-catalog": "catalog price label cannot parse alphabetic currency"},
    "UPD-92": {"recommendation": "recommendation numeric reranker cannot convert catalog ids to float weights"},
    "UPD-93": {"ad": "ad tracking cannot append campaign parameters to relative redirect"},
    "UPD-94": {"product-reviews": "review avatar cannot hash unencoded reviewer handle"},
    "UPD-95": {"cart": "cart bundle table has no entry for requested quantity"},
    "UPD-96": {"frontend": "catalog image cache buster cannot version a relative picture URL"},
    "UPD-97": {"product-catalog": "catalog compressed copy cannot decode legacy description as Base64"},
    "UPD-98": {"recommendation": "recommendation slate signature cannot hash product list without encoding"},
    "UPD-99": {"ad": "ad creative variant cannot fit base36 product id in 32-bit bucket"},
    "UPD-100": {"product-reviews": "review consensus cannot sum serialized scores"},
    "UPD-101": {"shipping": "app.shipping.quote_projection.missing_nanos"},
    "UPD-102": {"product-catalog": "app.catalog.price_projection"},
    "UPD-103": {"product-catalog": "catalog_nullable_picture_projection_lost"},
    "UPD-104": {"product-catalog": "app.catalog.category_prefix_empty"},
    "UPD-105": {"currency": "app.currency.rate_lookup.source_empty"},
    "UPD-106": {"product-catalog": "catalog preview builder was copied after its first write"},
    "UPD-107": {"cart": "cart_deferred_sort_source_cleared"},
    "UPD-108": {"product-catalog": "catalog_queryrow_borrowed_bytes_rejected"},
    "UPD-109": {"shipping": "app.shipping.quote_body.phase"},
    "UPD-110": {"frontend": "app.frontend.product_id.shape"},
    "UPD-111": {"frontend": "app.frontend.recommendation_rank.name_replaced"},
    "UPD-112": {"frontend": "app.frontend.cart_snapshot.key_type"},
    "UPD-113": {"frontend": "app.frontend.checkout_receipt.line_mutability"},
    "UPD-114": {"frontend": "app.frontend.cart_normalization.product_id"},
    "UPD-115": {"frontend": "app.frontend.product_categories.shape"},
    "UPD-116": {"cart": "app.cart.mutation_gate.release_count"},
    "UPD-117": {"cart": "app.cart.response.user_id_shape"},
    "UPD-118": {"cart": "app.cart.storage_payload.shape"},
    "UPD-119": {"cart": "app.cart.storage_field.compatibility"},
    "UPD-120": {"frontend": "frontend_catalog_rpc_receiver_unbound"},
    "UPD-121": {"frontend": "app.frontend.cart_post.snapshot_phase"},
    "UPD-122": {"frontend": "app.frontend.cart_rpc.identity_route"},
    "UPD-123": {"frontend": "app.frontend.recommendation_batch.response_shape"},
    "UPD-124": {"quote": "quote_response_header_clone_discarded"},
    "UPD-125": {"frontend": "app.frontend.review_author_index.prototype"},
    "UPD-126": {"checkout": "app.checkout.cart_snapshot.item_state"},
    "UPD-127": {"product-catalog": "catalog_response_pool_released_before_marshal"},
    "UPD-128": {"frontend": "app.frontend.product_description.shape"},
    "UPD-129": {"product-catalog": "app.catalog.product_name.shape"},
    "UPD-130": {"checkout": "app.checkout.enrichment_index.state"},
    "UPD-131": {"frontend": "app.frontend.shadow_response.phase"},
    "UPD-132": {"quote": "app.quote.response_envelope.input_type"},
    "UPD-133": {"product-catalog": "app.catalog.description.spacing"},
    "UPD-134": {"recommendation": "session_recency = np.array([0.0], dtype=np.float32)"},
    "UPD-135": {"recommendation": "recommendation_probability_mass_invalid"},
    "UPD-136": {"recommendation": "recommendation_recent_history_zero_capacity"},
    "UPD-137": {"recommendation": "freshness_score = float(len(product_id)) / 100.0"},
    "UPD-138": {"recommendation": "app.recommendation.identity_transport"},
    "UPD-139": {"ad": "ad_sorted_dedup_missing_comparator"},
    "UPD-140": {"shipping": "shipping_breaker_counted_success"},
    "UPD-141": {"ad": "app.ads.delivery_budget"},
    "UPD-142": {"ad": "app.ads.copy_template"},
    "UPD-143": {"ad": "ad_eager_optional_fallback_cleared_builder"},
    "UPD-144": {"product-reviews": "product review stream closed before rows were materialized"},
    "UPD-145": {"product-reviews": "itertools.batched(review_cards, 2, strict=True)"},
    "UPD-146": {"product-reviews": "SELECT DISTINCT ON (username) username, description, score"},
    "UPD-147": {"product-reviews": "product_reviews.MergeFrom(product_reviews)"},
    "UPD-148": {"product-reviews": "description ->> 'text'"},
    "UPD-149": {"product-reviews": "review_builders.append("},
    "UPD-150": {"product-reviews": "app.product_reviews.score_order_correlation"},
    "UPD-151": {"product-reviews": 'whitespace_tokens = {ord(" "): [" "]}'},
    "UPD-152": {"ad": "ad batch marshaller cast Object array to protobuf creative array"},
    "UPD-153": {"cart": "cart create transaction required an existing hash field"},
    "UPD-154": {"ad": "app.ads.reach_sketch.cardinality"},
    "UPD-155": {"product-reviews": "response_digest = hashlib.sha256()"},
    "UPD-156": {"frontend": "frontend cart hydration completed before async items"},
    "UPD-157": {"product-reviews": "PREPARE product_review_lookup(text)"},
    "UPD-158": {"checkout": "checkout parallel enrichment waited before draining results"},
    "UPD-159": {"recommendation": "dataclasses.replace(result, score=float(result[1]))"},
    "UPD-160": {"product-reviews": "WHERE product_id= %s LIMIT %s"},
    "UPD-161": {"ad": "ad attribution identity index replaced selected creatives with defaults"},
    "UPD-162": {"product-reviews": 'cursor.execute("SAVEPOINT product_review_row_snapshot")'},
    "UPD-163": {"product-reviews": "app.product_reviews.metric_cache"},
    "UPD-164": {"currency": "currency formatter state leaked into response code"},
    "UPD-165": {"ad": "app.ads.delivery_queue"},
    "UPD-166": {"recommendation": "x-recommendation-cursor-bin"},
    "UPD-167": {"checkout": "tax-aware quote request rejected by legacy shipping endpoint"},
    "UPD-168": {"checkout": "checkout payment adapter requires tok_ card reference"},
    "UPD-169": {"checkout": "checkout shipping adapter requires quote-v2 envelope"},
    "UPD-170": {"product-catalog": "catalog revision digest retained serialized product prefix"},
    "UPD-171": {"payment": "payment redaction view mutated validator input"},
    "UPD-172": {"frontend": "frontend product snapshot lost own enumerable fields"},
    "UPD-173": {"shipping": "shipping quote snapshot overlapped normalization borrow"},
    "UPD-174": {"frontend": "checkout receipt reconciliation lost line identifiers"},
    "UPD-175": {"frontend": "frontend product digest omitted nested price fields"},
    "UPD-176": {"cart": "cart reservation delta leaked into customer quantity"},
    "UPD-177": {"shipping": "shipping parcel consolidation priced lines instead of units"},
    "UPD-178": {"cart": "cart page projection dropped the final stored line"},
    "UPD-179": {"cart": "cart revision counter attempted numeric increment on protobuf payload"},
    "UPD-180": {"frontend": "recommendation set header reordered the ranked response"},
    "UPD-181": {"email": "email newline canonicalizer replaced an unchanged body with nil"},
    "UPD-182": {"currency": "currency minor-unit fast path interpreted nanos as millionths"},
    "UPD-183": {"product-catalog": "catalog HTML pre-escaping double-encoded product copy"},
    "UPD-184": {"product-catalog": "catalog category count metadata encoded a control character"},
    "UPD-185": {"product-reviews": "review role suffix cleanup treated suffixes as a character set"},
    "UPD-186": {"recommendation": "recommendation bounded-slate capacity dropped a ranked candidate"},
    "UPD-187": {"recommendation": "recommendation centered query reached an uncentered item index"},
    "UPD-188": {"recommendation": "recommendation privacy projection erased signed user features"},
    "UPD-189": {"recommendation": "recommendation explanation adapter reversed nearest-neighbor order"},
    "UPD-190": {"recommendation": "recommendation cursor pagination skipped alternating products"},
    "UPD-191": {"ad": "ad structured-copy envelope reached a scalar-text consumer"},
    "UPD-192": {"ad": "ad copy checksum consumed only one byte of the creative text"},
    "UPD-193": {"ad": "ad no-replacement allocator repeated the same creative"},
    "UPD-194": {"ad": "ad frequency cap initialized unseen creatives at the limit"},
    "UPD-195": {"ad": "ad disclosure expansion invalidated the active creative iterator"},
    "UPD-196": {"product-reviews": "review page merge emitted a row outside username order"},
    "UPD-197": {"product-reviews": "review pseudonymization emitted a full digest as the display name"},
    "UPD-198": {"product-reviews": "review moderation chunk dropped its boundary record"},
    "UPD-199": {"product-reviews": "review excerpt adapter returned the tail beyond its character budget"},
    "UPD-200": {"product-reviews": "review localized decimal reached the dot-decimal API contract"},
}

# UPD-09 clears the bar only at 8 rotation slots; the patch ships the module default of 4, which
# does not. Choosing the value *is* the flags-and-constants defect, so this is content, not a
# workaround (see PATCH_DIR / "UPD-09.md").
ENV_OVERRIDES: dict[str, dict[str, dict[str, str]]] = {
    "UPD-09": {"recommendation": {"RECOMMENDATION_ROTATION_SLOTS": "8"}},
}


@dataclass(frozen=True)
class Patch:
    """One update patch and everything needed to build and roll it."""

    id: str
    patch_file: Path
    services: tuple[str, ...]
    category: str = "code-bug"

    def anchor(self, service: str) -> str | None:
        return ANCHORS.get(self.id, {}).get(service)

    def env(self, service: str) -> dict[str, str]:
        return ENV_OVERRIDES.get(self.id, {}).get(service, {})


def parse_services(document: str) -> tuple[str, ...]:
    """Read the services out of a problem document's metadata header.

    The header spells multi-service seeds two ways — `frontend + checkout` and `quote (+ frontend)`
    — so tokens are extracted rather than split on a single separator.
    """
    match = _SERVICE_HEADER.search(document)
    if not match:
        raise CatalogError("document has no '**Service:**' metadata header")
    return tuple(_SERVICE_TOKEN.findall(match.group("services")))


def parse_category(document: str) -> str:
    """Map the problem document's SoCC subtype to the runtime taxonomy category."""
    match = _SUBTYPE_HEADER.search(document)
    if not match:
        raise CatalogError("document has no '**subtype:**' metadata header")
    subtype = match.group("subtype").strip()
    if subtype in _CONFIGURATION_SUBTYPES:
        return "configuration"
    if subtype in _CODE_BUG_SUBTYPES:
        return "code-bug"
    raise CatalogError(f"document has unsupported SoCC subtype {subtype!r}")


def load(patch_id: str) -> Patch:
    patch_file = PATCH_DIR / f"{patch_id}.patch"
    document = PATCH_DIR / f"{patch_id}.md"
    if not patch_file.is_file() or not document.is_file():
        raise CatalogError(f"{patch_id}: expected both {patch_file.name} and {document.name}")
    content = document.read_text()
    return Patch(patch_id, patch_file, parse_services(content), parse_category(content))


def load_all() -> tuple[Patch, ...]:
    ids = sorted(
        (path.stem for path in PATCH_DIR.glob("UPD-*.patch")),
        key=lambda patch_id: int(patch_id.removeprefix("UPD-")),
    )
    if not ids:
        raise CatalogError(f"no update patches found under {PATCH_DIR}")
    return tuple(load(patch_id) for patch_id in ids)
