# Roadmap
This is the project's roadmap.
RULES:
- The "Features" section must not be changed
- When done, each bullet point of the "Phase" sections must be marked done by appending `[DONE]` at the end of the line

## Features
The priority is to develop first all the features for the university project, they are:
- Colab notebook with the imported local model: choose a local model and make it work
- The instructions to develop the LLM Wiki in the [AGENTS source file](./src/harness/AGENTS.md)
- The MCP server with it's tool calls: for the professor is enough that the notebook's cells are executed so we could test the notebook directly against the homelab server
- Some sort of evaluation of the agent (TBD)

## Phase 0: Repository setup
- Write AGENTS.md [DONE]
- Configure skills [DONE]
- Understand how to feed context and constraints to the agent for this project [DONE]
- Declare files, architecture, intentions in the README so it can be used [DONE]
- Prepare data, decide where everything will go [DONE]
- Understand how it will work in Colab vs. in production [DONE]

## Phase 1: Interfaces
- Define MCP calls: as much as possible to let the agent troubleshoot [DONE]
- Understand the harness and how to link everything in Colab [DONE]
- Understand Python uv projects [DONE]

### RAG
Relevant files: config/rag_sources.yaml, fetch_docs.py, preprocess.py, rag_indexer.py, rag_retriever.py

Modules:
1. Retrieval stack: BAAI/bge-base-en-v1.5 + Milvus Lite native BM25 (RRF) + optional cross-encoder/ms-marco-MiniLM-L-6-v2 reranker.
2. Docs to index: docker/docs, prometheus/prometheus, openzfs/openzfs-docs, canonical/ubuntu-server-documentation
3. Git tracking: nothing gets tracked apart from: rag_sources.yaml and source code.

### Wiki
Define how the Wiki works: in Colab vs. in prod, which skill to use??

## Phase 2: Testing
- Run the MCP server in the homelab, wire it up to the Docker socket and test the tool calls both locally and over HTTP
- Write server's documentation so that the first Wiki can be formed


## Phase 3: Notebooks