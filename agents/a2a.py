"""Agent-to-agent links over A2A, the open Agent2Agent protocol.

`link(team)` serves a team's members on a local A2A server (Agno's A2A interface on
FastAPI, in-process on a free port) and swaps each member for an A2A remote agent, so
the leader's delegation goes out as an A2A message over HTTP and the member's answer
comes back as an A2A task. A member that is a team itself (Scouting) is served as a
team, and its own members are linked the same way, on the same server.

    async with a2a.link(team):
        response = await team.arun(question)

A2A carries back only text, which would lose each member's structured report, tool
calls and token costs (the bench, the cost check and Scouting's grounding read them).
So the server keeps each run as it finishes, and the leader's run gets them back in
place of the text, matched by run id (A2A's task id is the run id).

Each member's role travels in its agent card's description, which is what the leader
reads to decide whom to ask.
"""

import asyncio
from contextlib import asynccontextmanager

import uvicorn
from agno.agent import RemoteAgent
from agno.os.interfaces.a2a import A2A
from agno.team import RemoteTeam, Team
from agno.utils.team import get_member_id
from fastapi import FastAPI

TIMEOUT = 600.0  # seconds; a specialist reading the league can take a few minutes

# shortcut: one address for the whole process; two questions at once would see the later one's.
last_url = None  # the most recent A2A server's address, shown in the game


# Agno's A2A remotes fetch their agent card with a blocking HTTP call each time the leader
# reads a member's name, which would stall the server running in this same event loop.
# These read the card once, asynchronously, when linked.
class _RemoteAgent(RemoteAgent):
    card = None

    @property
    def _agent_config(self):
        return self.card


class _RemoteTeam(RemoteTeam):
    card = None

    @property
    def _team_config(self):
        return self.card


async def _remote(url: str, member):
    if isinstance(member, Team):
        remote = _RemoteTeam(f"{url}/a2a/teams/{member.id}", member.id, timeout=TIMEOUT, protocol="a2a")
        remote.card = await remote.get_team_config()
    else:
        remote = _RemoteAgent(f"{url}/a2a/agents/{member.id}", member.id, timeout=TIMEOUT, protocol="a2a")
        remote.card = await remote.get_agent_config()
    return remote


def _all_members(team: Team):
    for member in team.members:
        yield member
        if isinstance(member, Team):
            yield from _all_members(member)


def put_back(run, runs: dict):
    """The run with each member's A2A answer replaced by the member's own run, at any depth."""
    if getattr(run, "member_responses", None):
        run.member_responses = [put_back(runs.get(r.run_id, r), runs) for r in run.member_responses]
    return run


@asynccontextmanager
async def link(team):
    if not isinstance(team, Team):  # a stand-in from a test: nothing to serve
        yield team
        return
    global last_url
    runs = {}

    def keep(run_output):
        runs[run_output.run_id] = run_output

    def restore(run_output):
        put_back(run_output, runs)

    members = list(_all_members(team))
    saved = {id(t): (t.post_hooks, t.description) for t in [team, *members]}
    for member in members:
        member.id = member.id or get_member_id(member)  # the A2A server finds each member by its id
        member.description = member.description or member.role
        member.post_hooks = [*(member.post_hooks or []), keep]
    team.post_hooks = [*(team.post_hooks or []), restore]

    teams = [team, *(m for m in members if isinstance(m, Team))]
    local = {id(t): t.members for t in teams}
    app = FastAPI()
    app.include_router(A2A(agents=[m for m in members if not isinstance(m, Team)] or None,
                           teams=[m for m in members if isinstance(m, Team)] or None).get_router())
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    serving = asyncio.create_task(server.serve())
    try:
        while not server.started:
            if serving.done():
                serving.result()  # raises why the server couldn't start
                raise RuntimeError("The A2A server stopped before it started.")
            await asyncio.sleep(0.01)
        url = last_url = "http://127.0.0.1:%d" % server.servers[0].sockets[0].getsockname()[1]
        print(f"A2A server for {team.name or 'team'}: {url}", flush=True)
        for t in teams:
            t.members = [await _remote(url, m) for m in t.members]
        yield team
    finally:
        for t in teams:
            t.members = local[id(t)]
        for t in [team, *members]:
            t.post_hooks, t.description = saved[id(t)]
        server.should_exit = True
        await serving
