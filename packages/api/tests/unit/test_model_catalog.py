"""Model catalog: no retired model names survive, and old DBs get migrated."""

import pytest
from sqlalchemy import select

from src.agent import model_catalog as mc
from src.agent.llm_clients import LiteLLMClient, create_llm_client
from src.models.integration import Integration, IntegrationPurpose
from src.models.llm_model import LLMModel
from src.models.llm_provider import LLMProvider
from src.services.seed_service import SeedService


class TestUpgrade:
    def test_retired_names_map_to_current(self):
        assert mc.upgrade("claude-sonnet-4-5-20250929") == "claude-sonnet-5-5"
        assert mc.upgrade("anthropic/claude-3-haiku-20240307") == "anthropic/claude-haiku-5-5"
        assert mc.upgrade("gpt-4o") == "gpt-6.1-terra"

    def test_empty_uses_provider_default(self):
        assert mc.upgrade(None, "google") == "gemini-3.8-flash"
        assert mc.upgrade("", None) == mc.DEFAULT_MODEL

    def test_unknown_names_pass_through(self):
        assert mc.upgrade("some-future-model") == "some-future-model"

    def test_upgrade_targets_exist_in_catalog(self):
        names = {m["name"] for entries in mc.CATALOG.values() for m in entries}
        assert set(mc.UPGRADES.values()) <= names
        assert set(mc.DEFAULT_MODELS.values()) <= names
        assert not names & set(mc.UPGRADES)

    def test_client_never_sends_a_retired_model(self):
        client = create_llm_client("anthropic", "key", "claude-sonnet-4-5-20250929", ["gpt-4o"])
        assert client.model == "anthropic/claude-sonnet-5-5"
        assert client.fallback_models == ["gpt-6.1-terra"]
        assert client._litellm_name("claude-3-haiku-20240307") == "anthropic/claude-haiku-5-5"


@pytest.mark.asyncio
class TestSeedMigration:
    async def test_existing_db_moves_to_current_models(self, db_session):
        provider = LLMProvider(id="prov-a", name="anthropic", display_name="Anthropic", base_url="https://api.anthropic.com")
        old = LLMModel(
            id="m-old", provider_id="prov-a", name="claude-sonnet-4-5-20250929",
            display_name="Claude 4.5 Sonnet", max_tokens=200000,
        )
        db_session.add_all([provider, old])
        await db_session.flush()
        integ = Integration(
            id="i-1", name="Default Chat", purpose=IntegrationPurpose.CHAT,
            provider_id="prov-a", model_id="m-old", is_default=True,
        )
        db_session.add(integ)
        await db_session.commit()

        await SeedService(db_session).seed_initial_data()

        new = (await db_session.execute(
            select(LLMModel).where(LLMModel.name == "claude-sonnet-5-5")
        )).scalar_one()
        await db_session.refresh(old)
        await db_session.refresh(integ)
        assert old.active is False and old.deprecated is True
        assert integ.model_id == new.id
