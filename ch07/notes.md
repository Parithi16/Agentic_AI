## A teammate wants your order tools inside their IDE assistant. How do you give them that?
   1) agent.py imports TOOLS_SCHEMA and execute_tool straight from desk_tools.py inside one local process. A teammate's IDE assistant cannot import your local Python module directly.
   2) TOOLS_SCHEMA uses OpenAI's function-calling structure. Other clients or IDEs may expect a different tool schema format.
   3) desk_tools.py reads D:/orders.db, D:/catalog.csv, and outbox/ on our machine. A remote or separate tool client does not have direct access to those local files.

   Solution: : To share these tools now, you would have to build a separate HTTP/API service, handle auth, and write an IDE adapter—duplicating glue code outside desk.

## Add a third-party capability (a shipping-carrier API, Slack, GitHub). Count the lines of custom glue
    === FINAL ANSWER ===
    Here are the latest open GitHub issues for **openai/openai-python**:

    | # | Title | State | Link |
    |---|-------|-------|------|
    | 4350 | Allow callers to omit `strict` and `parameters` from `FunctionToolParam` | open | [View issue](https://github.com/openai/openai-python/issues/4350) |
    | 4349 | Allow callers to omit `detail` from `ResponseInputImageParam` | open | [View issue](https://github.com/openai/openai-python/issues/4349) |

    The API indicates there are **5 open issues total**, but only the two most recent are shown in this response. You can view all open issues directly on the [repository's issues page](https://github.com/openai/openai-python/issues?q=is%3Aissue+is%3Aopen).

    [status: completed | steps: 2 | in: 3215 / out: 383 | 11.6s]

    Custom glue lines count:
        1) Auth + headers + HTTP request + error handling + response trimming: ~28 lines
        2) JSON schema definition: ~20 lines
        3) Registry wiring: 1 line
        4) Total: ~50 lines of bespoke glue for a single endpoint of a single service—and it only works inside  
           our desk CLI.

## Imagine 5 agents and 10 systems. How many integrations is that?
    Integrations required: 5 X 10 = 50 custom integrations