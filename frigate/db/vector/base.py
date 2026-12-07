"""Backend-neutral interface for storing and querying event embeddings."""

from typing import Literal, Protocol

VectorKind = Literal["thumbnail", "description"]

# maps each embedding kind to the table and vector column that hold it
VECTOR_TABLES: dict[VectorKind, tuple[str, str]] = {
    "thumbnail": ("vec_thumbnails", "thumbnail_embedding"),
    "description": ("vec_descriptions", "description_embedding"),
}


def vector_table(kind: VectorKind) -> tuple[str, str]:
    """Return the table and column names that store the given embedding kind.

    Args:
        kind: The embedding kind

    Returns:
        A tuple of (table name, vector column name)

    Raises:
        ValueError: If the kind is not a known embedding kind
    """
    try:
        return VECTOR_TABLES[kind]
    except KeyError:
        raise ValueError(f"Unknown embedding kind: {kind}") from None


class VectorStore(Protocol):
    """Operations Frigate needs from an embeddings store."""

    def create_embeddings_tables(self) -> None:
        """Create the embeddings tables if they do not exist."""
        ...

    def drop_embeddings_tables(self) -> None:
        """Drop the embeddings tables if they exist."""
        ...

    def upsert_embeddings(
        self, table: str, column: str, embeddings: dict[str, bytes]
    ) -> None:
        """Write embeddings for the given ids, replacing any that exist."""
        ...

    def delete_embeddings_thumbnail(self, event_ids: list[str]) -> None:
        """Delete thumbnail embeddings for the given event ids."""
        ...

    def delete_embeddings_description(self, event_ids: list[str]) -> None:
        """Delete description embeddings for the given event ids."""
        ...

    def get_embedding(self, kind: VectorKind, event_id: str) -> bytes | None:
        """Return the stored embedding for an id, or None if there is none."""
        ...

    def search_embeddings(
        self,
        kind: VectorKind,
        query: bytes,
        k: int = 100,
        event_ids: list[str] | None = None,
    ) -> list[tuple[str, float]]:
        """Return up to k (id, distance) pairs nearest to the query vector."""
        ...

    def find_embedding_ids_like(
        self, kind: VectorKind, pattern: str
    ) -> list[tuple[str]]:
        """Return the ids matching a SQL LIKE pattern, as one-element rows."""
        ...
