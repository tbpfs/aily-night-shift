# Aily's AI Night Shift

[繁體中文](README.md) | [Two-minute demo video](docs/demo-en.mp4)

A website breaks at 3 a.m. AI agents find the cause and propose a repair. Nothing changes until a person approves it. If no runbook covers the problem, the agents say so and hand it to a person with the likely cause.

This is a local prototype. You break a sandbox shop yourself, watch the investigation, and decide whether to approve.

- **Built with** Google ADK, FastAPI, and Gemma 4 12B running on one 12 GB graphics card
- **Cloud cost** none; the code has no cloud model option
- **Not used yet** Gemini and Vertex AI (now called Gemini Enterprise Agent Platform)

## How it works

1. **Triage** checks every page and reads the site log.
2. **Investigate** looks at files and settings, then searches 40 runbooks.
3. **Repair** cites its evidence and proposes actions from an approved list.
4. **Safety gate** is plain code. It rejects actions that the site does not need, tries the repair on a copy, and shows what would still be broken.
5. **A person decides.** After approval, the repair runs and the next nightly job is simulated to check that the fix lasts.

The agents have no tool that can change the site.

## Do you need retrieval and several agents?

I tested four designs with the same model, tools, safety gate, and 39 cases. Eight cases are based on incidents that really happened on my own websites.

| Design | Correct | First proposal correct | Average seconds | Average tokens |
| --- | --- | --- | --- | --- |
| One agent + runbook search | **37/39** | 34/39 | 14.1 | 13,693 |
| Three agents + runbook search (current product) | 36/39 | 32/39 | 21.2 | 9,219 |
| One agent, no runbooks | 34/39 | 26/39 | 14.2 | 8,561 |
| One agent, all runbooks in the prompt | 30/39 | 30/39 | 19.9 | 49,063 |

Every answer is in [eval/published](eval/published/2026-12-30-four-designs.json).

None of them made a wrong change to the site, because code blocks actions that are not needed.

What I learned:

- **Runbooks matter for things a model cannot guess.** Without them, the model put a deleted file back but left the rule that deleted it. The site would have failed again the next night.
- **More text in the prompt made it worse.** When no runbook had the answer, the model read the log again and again until it ran out of calls.
- **Three agents were not better than one.** They were slower, and a one-case difference does not show a winner.
- **Keyword search misses other wording.** One real incident said "credentials file missing" while the runbook said "auth config". Both search designs missed the runbook and called a person.

### Finding a runbook that uses other words

The comparison above used keyword search. I then wrote 40 search queries that mostly avoid the runbooks' own words, and committed them before trying any change. This scores only the search: is the right runbook in the top 3?

| Search | 20 tuning queries | 20 held-out queries | Held-out, ranked first |
| --- | --- | --- | --- |
| Keyword (default) | 11/20 | 11/20 | 7/20 |
| By meaning (`nomic-embed-text-v1.5`) | **19/20** | **19/20** | 15/20 |

Word stemming and mixing both searches were also tried. Both were worse than search by meaning alone on the tuning queries, so I dropped them. The rank of every query is in the [search record](eval/published/2026-12-30-search.json). **This shows that the runbook is found, not that the agent repairs more sites.** That needs a new run with the real model, so keyword search is still the default.

Limits of these tests:

- Each case ran once. On the 16 cases that were new to every design, all four scored 14 or 15.
- I wrote both the cases and the runbooks. The incident cases are rebuilt from my notes, not raw production logs.
- 23 older cases had been used to tune the three-agent version.
- I also wrote the search queries, and made them hard on purpose.
- The results come from the model and the safety code together.

## Run it

Install the packages in `pyproject.toml`, including `dev`, then:

```
python -m uvicorn --factory nightshift.app:create_app --host 127.0.0.1 --port 8792
```

Open <http://127.0.0.1:8792/?lang=en>. By default a scripted stand-in answers. **It is not AI** and only checks that the flow works. To use a real local model, start LM Studio, load a model that supports tool use, and set `NIGHTSHIFT_BACKEND=lmstudio` and `NIGHTSHIFT_MODEL`.

```
python -m pytest -q
python eval/run_eval.py
python eval/search_eval.py
```

To search by meaning, load `nomic-embed-text-v1.5` in LM Studio and set `NIGHTSHIFT_EMBED_MODEL` to its name.

There is no sign-in, so keep it on your own computer.

## Next

1. Run the real model again to see if search by meaning leads to more correct repairs.
2. Decide whether one agent is enough.
3. Sign-in and roles.
4. A cloud deployment, tested again with a cloud model.
