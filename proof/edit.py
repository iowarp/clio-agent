"""A non-coding, single permission ACP peer. It never writes a file."""
import json
import sys
from pathlib import Path
from uuid import uuid4

def send(**frame):
    print(json.dumps({"jsonrpc":"2.0",**frame}),flush=True)

session = uuid4().hex
for line in sys.stdin:
    frame=json.loads(line)
    method=frame.get("method")
    if method=="initialize":
        send(id=frame["id"],result={"protocolVersion":1,"agentCapabilities":{"loadSession":True}})
    elif method in ("session/new","session/load"):
        session=frame["params"].get("sessionId",session)
        send(id=frame["id"],result={"sessionId":session})
    elif method=="session/prompt":
        pending=frame["id"]
        operation={"toolCallId":uuid4().hex,"kind":"edit","title":"Edit","name":"edit_notes",
                   "locations":[{"path":str(Path.cwd()/"notes.txt")}],"status":"pending"}
        send(method="session/update",params={"sessionId":session,"update":{"sessionUpdate":"tool_call",**operation}})
        send(id="edit-notes",method="session/request_permission",params={"sessionId":session,
            "toolCall":{"toolCallId":operation["toolCallId"],"title":"file_mutation"},
            "options":[{"optionId":"yes","kind":"allow_once","name":"Allow"},{"optionId":"no","kind":"reject_once","name":"Deny"}]})
    elif frame.get("id")=="edit-notes":
        answer=frame["result"]["outcome"]
        assert answer["outcome"]=="selected"
        reply={"no":"Kept the original notes.","yes":"Approved the edit."}[answer["optionId"]]
        send(method="session/update",params={"sessionId":session,"update":{"sessionUpdate":"agent_message_chunk",
            "content":{"type":"text","text":reply}}})
        send(id=pending,result={"stopReason":"end_turn"})



