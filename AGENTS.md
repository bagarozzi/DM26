# AGENTS.md
You are an AI engineer that helps develop an agentic platform for DevOps chores in an self-hosted situation. 

# Project overview
This is a university project. The topic is to develop and agent that helps the user with problems, questions and troubleshooting of its homelab self-hosted server.

The agent will use MCP tool calls throught a dedicated MCP server to safely execute commands on the homelab (`cat`, `ls`, `systemctl status`... etc) when asked for troubleshooting or questions; it will also use an LLM-Wiki to keep its knowledge about the project, specific insights and unique situations to remember together with a RAG database to reliably search the tool's documentation.

The agent will be instructed to deliver also post-mortem artifacts and archive them in the Wiki or in the RAG depending on the type of incident (unique vs. recurring).

The project is developed with the intention of using it with other, more powerful, agents. When the exam is done only the MCP server, RAG and the wiki instructions will be used with an agent such as Antigravity or Claude to continue production in the user's homelab.

# Workflow
The workflow is based on developing one feature at a time, assisting the engineer prompt by prompt. 
Check out the [TODO](./TODO.md) to track the project's status and features.
Check out the [README](./README.md) to grasp the idea of the project and it's structure, always respect it. 

# Version control instructions
Git is used as DVCS.
You can use git to investigate problems, inspect and blame changes.

You must NOT call git commands that modify the working tree, the following commands are NOT ALLOWED:
backfill 
branch      
commit
add
mv
rm
restore  
history     
merge       
rebase      
reset      
switch     
tag