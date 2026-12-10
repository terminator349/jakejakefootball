"""The agent-to-agent links over A2A (agents/a2a.py). No API key needed: the team is
linked and its A2A server read, but no model is asked anything."""

import asyncio
from types import SimpleNamespace

import httpx
from agno.agent import RemoteAgent
from agno.team import RemoteTeam

from agents import a2a, gm


def test_the_gm_reaches_every_specialist_over_a2a():
    team = gm.build_gm_team(None, None, None, None)
    scouting_team = team.members[2]

    async def go():
        async with a2a.link(team) as linked:
            members = [(type(m), m.protocol, m.name, m.description) for m in linked.members]
            scouts = [(type(m).__name__, m.name) for m in scouting_team.members]  # the director's own links
            async with httpx.AsyncClient() as client:
                card = (await client.get(f"{linked.members[0].base_url}/.well-known/agent-card.json")).json()
            return members, scouts, card

    members, scouts, card = asyncio.run(go())
    assert [m[2] for m in members] == ["Analytics", "Cap & Contracts", "Scouting", "Coaching", "Medical"]
    assert all(issubclass(t, RemoteTeam if name == "Scouting" else RemoteAgent) and protocol == "a2a"
               for t, protocol, name, _ in members)
    assert all(description for *_, description in members)  # each role travels in the agent card
    assert card["name"] == "Analytics" and card["url"].endswith("/a2a/agents/analytics/v1/message:stream")
    # Afterwards the team is as it was built, for the org chart and the next question.
    assert [type(m).__name__ for m in team.members] == ["Agent", "Agent", "Team", "Agent", "Agent"]
    assert [m.name for m in team.members[2].members] == ["Pro scout, offense", "Pro scout, defense", "Draft"]
    assert scouts == [("_RemoteAgent", "Pro scout, offense"), ("_RemoteAgent", "Pro scout, defense"),
                      ("_RemoteAgent", "Draft")]
    assert not team.post_hooks and team.members[0].description is None


def test_each_members_own_run_comes_back_in_place_of_its_a2a_text():
    scout = SimpleNamespace(run_id="s", content="{text}", member_responses=None)
    director = SimpleNamespace(run_id="d", content="{text}", member_responses=[scout])
    gm_run = SimpleNamespace(run_id="g", member_responses=[SimpleNamespace(run_id="d", content="{text}")])
    own_scout = SimpleNamespace(run_id="s", content="ScoutReport", member_responses=None)
    a2a.put_back(gm_run, {"d": director, "s": own_scout})
    assert gm_run.member_responses == [director] and director.member_responses == [own_scout]


def test_a_stand_in_team_runs_as_it_is():
    stand_in = SimpleNamespace(arun=None)

    async def go():
        async with a2a.link(stand_in) as linked:
            return linked
    assert asyncio.run(go()) is stand_in
