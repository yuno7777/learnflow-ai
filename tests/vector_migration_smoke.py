"""Copy the disposable Chroma fixture to pgvector and compare the retrieved citation."""
import asyncio
import json
import os
import sys
from pathlib import Path
from uuid import UUID

import asyncpg
import chromadb

from learnflow.rag.pgvector_store import PgVectorStore
from learnflow.rag.pgvector_reader import count_chunks, query_chunks
from learnflow.rag.pgvector_writer import delete_chunks, delete_chunks_where, upsert_chunks
from learnflow.rag.vector_migration import copy_collection, migrate_collection, promote_staged_chunks
from learnflow.config import settings
from learnflow.rag.vectorstore import VectorRecord, collection_name, get_vector_store, set_vector_store


async def verify():
    tenant = UUID(int=1)
    client = chromadb.HttpClient(host=os.environ["CHROMA_HOST"], port=int(os.environ["CHROMA_PORT"]))
    collection = client.get_collection(collection_name(tenant))
    source = collection.get(include=["documents", "metadatas", "embeddings"])
    assert source["ids"] == ["handbook:0"]

    connection = await asyncpg.connect(os.environ["VECTOR_TEST_DSN"])
    try:
        schema = Path(__file__).resolve().parents[1] / "ops/pgvector/001_chunks.sql"
        await connection.execute(schema.read_text(encoding="utf-8"))
        await connection.execute("""
            CREATE TEMP TABLE chunks (
                tenant uuid, id text, body text, metadata jsonb, embedding vector,
                PRIMARY KEY (tenant, id)
            )
        """)
        try:
            await copy_collection(collection, connection, UUID(int=2))
        except ValueError as exc:
            assert "tenant" in str(exc)
        else:
            raise AssertionError("Accepted a collection from another tenant")
        assert await connection.fetchval("SELECT count(*) FROM pg_temp.chunks") == 0
        for _ in range(2):
            copied = await copy_collection(collection, connection, tenant, batch_size=1)
            assert copied == 1
        assert await connection.fetchval("SELECT count(*) FROM pg_temp.chunks") == 1
        query = """
            SELECT id, body, metadata, embedding::text AS embedding
            FROM chunks WHERE tenant = $1 ORDER BY embedding <=> $2::vector LIMIT 1
        """
        row = await connection.fetchrow(query, tenant, "[1,0]")
        assert row["id"] == source["ids"][0]
        assert row["body"] == source["documents"][0]
        assert json.loads(row["metadata"]) == source["metadatas"][0]
        assert json.loads(row["embedding"]) == list(source["embeddings"][0])
        assert await connection.fetchrow(query, UUID(int=2), "[1,0]") is None
        # Exercise a real second page without depending on Chroma's record order.
        collection.add(ids=["appendix:0"], documents=["Appendix"],
                       metadatas=[{"page": 2}], embeddings=[[0.0, 1.0]])
        try:
            last_id = collection.get(limit=1, offset=1)["ids"][0]
            await connection.execute("TRUNCATE pg_temp.chunks")
            await connection.execute("""
                CREATE TEMP TABLE rejected_ids (id text PRIMARY KEY);
                CREATE FUNCTION pg_temp.reject_page() RETURNS trigger LANGUAGE plpgsql AS $reject$
                BEGIN
                    IF EXISTS (SELECT FROM pg_temp.rejected_ids WHERE id = NEW.id) THEN
                        RAISE check_violation USING MESSAGE = 'fixture rejects second page';
                    END IF;
                    RETURN NEW;
                END; $reject$;
                CREATE TRIGGER reject_page BEFORE INSERT ON pg_temp.chunks
                FOR EACH ROW EXECUTE FUNCTION pg_temp.reject_page()
            """)
            await connection.execute("INSERT INTO pg_temp.rejected_ids VALUES ($1)", last_id)
            try:
                await copy_collection(collection, connection, tenant, batch_size=1)
            except asyncpg.CheckViolationError as exc:
                assert "fixture rejects second page" in str(exc)
            else:
                raise AssertionError("Expected second-page write to fail")
            assert await connection.fetchval("SELECT count(*) FROM pg_temp.chunks") == 0
            await connection.execute("TRUNCATE pg_temp.rejected_ids")
            assert await copy_collection(collection, connection, tenant, batch_size=1) == 2
            ids = await connection.fetch("SELECT id FROM pg_temp.chunks WHERE tenant = $1", tenant)
            assert {record["id"] for record in ids} == {"handbook:0", "appendix:0"}
            # Compare the full ranked result and citations for each fixture vector.
            for probe in ([1.0, 0.0], [0.0, 1.0]):
                expected = collection.query(
                    query_embeddings=[probe], n_results=2,
                    include=["documents", "metadatas"],
                )
                rows = await connection.fetch(
                    """SELECT id, body, metadata FROM pg_temp.chunks
                       WHERE tenant = $1 ORDER BY embedding <=> $2::vector, id LIMIT 2""",
                    tenant, json.dumps(probe),
                )
                assert [row["id"] for row in rows] == expected["ids"][0]
                assert [row["body"] for row in rows] == expected["documents"][0]
                assert [json.loads(row["metadata"]) for row in rows] == expected["metadatas"][0]
            await connection.execute("""
                INSERT INTO pg_temp.chunks (tenant, id, body, metadata, embedding)
                VALUES ($1, 'unrelated', 'other tenant', '{}', '[0,1]')
            """, UUID(int=2))
            for _ in range(2):
                await promote_staged_chunks(connection, tenant)
            assert await connection.fetchval(
                "SELECT count(*) FROM learnflow_vector.chunks WHERE tenant = $1", UUID(int=2)
            ) == 0
        finally:
            collection.delete(ids=["appendix:0"])
    finally:
        await connection.close()
    reader = await asyncpg.connect(os.environ["VECTOR_TEST_DSN"])
    try:
        ids = await reader.fetch("SELECT id FROM learnflow_vector.chunks WHERE tenant = $1", tenant)
        assert {row["id"] for row in ids} == {"handbook:0", "appendix:0"}
        matches = await query_chunks(reader, tenant, [1.0, 0.0], top_k=2)
        assert [m.id for m in matches] == ["handbook:0", "appendix:0"]
        assert matches[0].text == source["documents"][0]
        assert matches[0].metadata == source["metadatas"][0]
        for page_filter in (2, [2, 99]):
            filtered = await query_chunks(reader, tenant, [1.0, 0.0], top_k=1, where={"page": page_filter})
            assert [m.id for m in filtered] == ["appendix:0"]
        for criteria in ({"page": []}, {"page": "2"}, {"page": 2, "missing": True}):
            assert await query_chunks(reader, tenant, [1.0, 0.0], top_k=2, where=criteria) == []
        assert [m.score for m in matches] == [1.0, 0.0]
        assert await query_chunks(reader, UUID(int=2), [1.0, 0.0], top_k=2) == []
        other_tenant = UUID(int=2)
        transaction = reader.transaction()
        await transaction.start()
        try:
            record = VectorRecord("handbook:0", [0.0, 1.0], "Separate handbook", {"page": 8})
            await upsert_chunks(reader, other_tenant, [record])
            replacement = VectorRecord(record.id, [1.0, 0.0], "Updated handbook", {"page": 9})
            await upsert_chunks(reader, other_tenant, [replacement])
            other_matches = await query_chunks(reader, other_tenant, [1.0, 0.0], top_k=1)
            assert [(m.id, m.text, m.metadata, m.score) for m in other_matches] == [
                (replacement.id, replacement.text, replacement.metadata, 1.0)
            ]
            assert await query_chunks(reader, tenant, [1.0, 0.0], top_k=2) == matches
            assert await count_chunks(reader, other_tenant) == 1
            assert await count_chunks(reader, tenant) == 2
        finally:
            await transaction.rollback()
        transaction = reader.transaction()
        await transaction.start()
        try:
            await delete_chunks(reader, UUID(int=2), ["handbook:0"])
            assert await query_chunks(reader, tenant, [1.0, 0.0], top_k=2) == matches
            await delete_chunks(reader, tenant, [])
            assert await query_chunks(reader, tenant, [1.0, 0.0], top_k=2) == matches
            await delete_chunks(reader, tenant, ["handbook:0"])
            remaining = await query_chunks(reader, tenant, [1.0, 0.0], top_k=2)
            assert [match.id for match in remaining] == ["appendix:0"]
        finally:
            await transaction.rollback()
        transaction = reader.transaction()
        await transaction.start()
        try:
            await upsert_chunks(
                reader, other_tenant,
                [VectorRecord("other", [1.0, 0.0], "Other", {"page": 2})],
            )
            try:
                await delete_chunks_where(reader, tenant, {})
            except ValueError:
                pass
            else:
                raise AssertionError("Empty filter should be rejected")
            await delete_chunks_where(reader, tenant, {"page": []})
            assert await count_chunks(reader, tenant) == 2
            await delete_chunks_where(reader, tenant, {"page": [2, 99]})
            assert [m.id for m in await query_chunks(reader, tenant, [1.0, 0.0], top_k=2)] == [
                "handbook:0"
            ]
            assert await count_chunks(reader, other_tenant) == 1
        finally:
            await transaction.rollback()
    finally:
        await reader.close()
    previous_backend, previous_dsn = settings.vector_store_backend, settings.pgvector_dsn
    settings.vector_store_backend = "pgvector"
    settings.pgvector_dsn = os.environ["VECTOR_TEST_DSN"]
    set_vector_store(None)
    store = get_vector_store()
    assert isinstance(store, PgVectorStore)
    settings.vector_store_backend, settings.pgvector_dsn = previous_backend, previous_dsn
    set_vector_store(None)
    isolated_tenant = UUID(int=314)
    try:
        await store.upsert(isolated_tenant, [
            VectorRecord("a", [1.0, 0.0], "A", {"page": 1}),
            VectorRecord("b", [0.0, 1.0], "B", {"page": 2}),
        ])
        assert await asyncio.gather(*(store.count(isolated_tenant) for _ in range(4))) == [2] * 4
        assert [m.id for m in await store.query(
            isolated_tenant, [1.0, 0.0], top_k=2, where={"page": 2}
        )] == ["b"]
        await store.delete(isolated_tenant, ids=["a"], where={"page": 2})
        assert await store.count(isolated_tenant) == 2
        await store.delete(isolated_tenant, ids=["b"], where={"page": 2})
        assert await store.count(isolated_tenant) == 1
    finally:
        await store.delete(isolated_tenant, ids=["a", "b"])
        await store.close()
        assert await store.count(isolated_tenant) == 0
        await store.close()
    # Run the migration against an empty destination inside a rollback-only transaction.
    migration_connection = await asyncpg.connect(os.environ["VECTOR_TEST_DSN"])
    transaction = migration_connection.transaction()
    await transaction.start()
    try:
        try:
            await migrate_collection(collection, migration_connection, tenant)
        except ValueError as exc:
            assert "already contains" in str(exc)
        else:
            raise AssertionError("Existing destination should be rejected")
        await migration_connection.execute(
            "DELETE FROM learnflow_vector.chunks WHERE tenant = $1", tenant
        )
        await migration_connection.execute("""
            CREATE FUNCTION pg_temp.corrupt_chunk() RETURNS trigger LANGUAGE plpgsql AS $corrupt$
            BEGIN
                NEW.body := 'corrupted';
                RETURN NEW;
            END; $corrupt$;
            CREATE TRIGGER corrupt_chunk BEFORE INSERT ON learnflow_vector.chunks
            FOR EACH ROW EXECUTE FUNCTION pg_temp.corrupt_chunk()
        """)
        try:
            await migrate_collection(collection, migration_connection, tenant, batch_size=1)
        except RuntimeError as exc:
            assert "do not match" in str(exc)
        else:
            raise AssertionError("Corrupted promotion should fail")
        assert await migration_connection.fetchval(
            "SELECT count(*) FROM learnflow_vector.chunks WHERE tenant = $1", tenant
        ) == 0
        await migration_connection.execute("DROP TRIGGER corrupt_chunk ON learnflow_vector.chunks")
        assert await migrate_collection(collection, migration_connection, tenant, batch_size=1) == 1
        assert await migration_connection.fetchval(
            "SELECT count(*) FROM learnflow_vector.chunks WHERE tenant = $1", tenant
        ) == 1
    finally:
        await transaction.rollback()
        await migration_connection.close()
    command_tenant = UUID(int=315)
    command_collection = client.get_or_create_collection(collection_name(command_tenant))
    command_collection.add(
        ids=["cli:0"], documents=["CLI fixture"], metadatas=[{"page": 4}], embeddings=[[1.0, 0.0]]
    )
    try:
        env = dict(os.environ, PGVECTOR_DSN=os.environ["VECTOR_TEST_DSN"])

        async def run_command(*args):
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "learnflow.rag.migrate_vectors",
                "--tenant", str(command_tenant),
                "--chroma-host", os.environ["CHROMA_HOST"],
                "--chroma-port", os.environ["CHROMA_PORT"],
                *args, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await process.communicate()
            return process.returncode, stdout, stderr

        status, stdout, stderr = await run_command()
        assert status == 0, stderr.decode()
        assert b"Migrated 1 chunks" in stdout
        status, stdout, stderr = await run_command("--verify-only")
        assert status == 0, stderr.decode()
        assert b"Verified 1 chunks" in stdout
        check = await asyncpg.connect(os.environ["VECTOR_TEST_DSN"])
        try:
            assert await check.fetchval(
                "SELECT count(*) FROM learnflow_vector.chunks WHERE tenant = $1", command_tenant
            ) == 1
            await check.execute(
                "UPDATE learnflow_vector.chunks SET body = 'Changed' WHERE tenant = $1",
                command_tenant,
            )
            status, _, stderr = await run_command("--verify-only")
            assert status == 1, stderr.decode()
            assert b"do not match the source" in stderr
            assert await check.fetchval(
                "SELECT body FROM learnflow_vector.chunks WHERE tenant = $1", command_tenant
            ) == "Changed"
        finally:
            await check.execute(
                "DELETE FROM learnflow_vector.chunks WHERE tenant = $1", command_tenant
            )
            await check.close()
    finally:
        client.delete_collection(collection_name(command_tenant))
    assert collection.count() == 1


if __name__ == "__main__":
    asyncio.run(verify())
