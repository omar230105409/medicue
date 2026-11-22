from pydantic import BaseModel, ConfigDict


class CatalogItemOut(BaseModel):
    """A reference entry the app can prefill a medicine from. Information only, not medical advice."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    generic_name: str | None
    strength: str | None
    form: str | None
    uses: str | None
    warnings: str | None
