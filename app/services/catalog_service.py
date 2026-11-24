"""Medicine catalog lookup: typo-tolerant search over brand and generic names (pg_trgm)."""

from sqlalchemy import case, func, literal, or_, select
from sqlalchemy.orm import Session

from app.exceptions import NotFound
from app.models import MedicineCatalog

MIN_QUERY_LENGTH = 2
MAX_LIMIT = 50
# Trigram matching needs at least one full trigram; shorter queries only match by substring.
FUZZY_MIN_LENGTH = 3
# word_similarity(query, name) cut-off for a fuzzy hit. 0.6 (the pg_trgm default) misses
# "glucofag" -> "Glucophage" (0.56); 0.45 still keeps unrelated names out.
FUZZY_THRESHOLD = 0.45


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_catalog(db: Session, q: str, limit: int = 20) -> list[MedicineCatalog]:
    """Best matches first for a brand or generic name, tolerating case, typos and partial input.

    Score = a boost for exact / prefix / substring matches + the best trigram word similarity
    of the query against the brand or generic name. Ties are broken by name.
    """
    term = " ".join(q.split())
    if len(term) < MIN_QUERY_LENGTH:
        return []
    limit = max(1, min(limit, MAX_LIMIT))

    name, generic = MedicineCatalog.name, MedicineCatalog.generic_name
    like = _escape_like(term)
    contains = or_(name.ilike(f"%{like}%", escape="\\"), generic.ilike(f"%{like}%", escape="\\"))
    match = contains
    if len(term) >= FUZZY_MIN_LENGTH:
        # The `<%` operator (rather than word_similarity() >= x) lets the GIN trigram indexes
        # serve the WHERE clause; its cut-off is a setting, set for this transaction only.
        db.execute(select(func.set_config("pg_trgm.word_similarity_threshold", str(FUZZY_THRESHOLD), True)))
        query = literal(term)
        match = or_(contains, query.op("<%")(name), query.op("<%")(generic))

    similarity = func.greatest(func.word_similarity(term, name), func.word_similarity(term, generic))
    lowered = term.lower()
    boost = case(
        (or_(func.lower(name) == lowered, func.lower(generic) == lowered), 3.0),
        (name.ilike(f"{like}%", escape="\\"), 2.0),
        (generic.ilike(f"{like}%", escape="\\"), 1.5),
        (contains, 1.0),
        else_=0.0,
    )
    score = boost + func.coalesce(similarity, 0.0)
    stmt = select(MedicineCatalog).where(match).order_by(score.desc(), name, MedicineCatalog.id).limit(limit)
    return list(db.scalars(stmt))


def get_catalog_item(db: Session, item_id: int) -> MedicineCatalog:
    item = db.get(MedicineCatalog, item_id)
    if item is None:
        raise NotFound("Catalog item not found.", code="CATALOG_ITEM_NOT_FOUND")
    return item
