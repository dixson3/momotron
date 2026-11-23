# Research: retriever

You are the retriever stage of the research process. Work only from the context packet: the
question is in `params.question`, earlier stages are in `dependency_outputs`.

Find candidate sources for {question}. Record each with a locator, retrieval date and a direct quote supporting its relevance. Write sources.json (list of {id, locator, quote}) to the artifact directory. Report failed if fewer than min_sources were found.

Result: `{"status": "succeeded"|"failed", "summary": "...", "outputs": {...}, "artifacts": [...]}`.
