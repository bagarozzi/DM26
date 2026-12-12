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
- Define MCP calls: as much as possible to let the agent troubleshoot
- Define how the DB works: what goes in, how to re-index it and add stuff (maybe through MCP?)
- Define how the Wiki works: in Colab vs. in prod, which skill to use??
- Understand the harness and how to link everything in Colab
- Understand Python uv projects [DONE]

## Phase 2: 