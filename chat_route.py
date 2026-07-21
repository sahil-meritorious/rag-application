import base64
import os
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel

from agent import LangChainAgent
from auth import UserOut, get_current_user
from db import get_db_connection

# Initialize the LangChain agent (stateless - see agent.py)
agent = LangChainAgent()

router = APIRouter()

UPLOAD_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

ALLOWED_IMAGE_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/gif", "image/webp"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024  # 5MB
MAX_HISTORY_MESSAGES = 12  # last 6 exchanges - keeps prompt context bounded


class ToolCall(BaseModel):
    tool_name: str
    tool_input: dict
    tool_output: str


class ChatResponseWithToolCalls(BaseModel):
    chat_id: int
    question_id: int
    answer: str
    tool_calls: list[ToolCall] = []
    attachment_url: Optional[str] = None


class ChatSummary(BaseModel):
    chat_id: int
    created_at: str
    question_count: int
    title: Optional[str] = None


class QuestionDetail(BaseModel):
    question_id: int
    question_text: str
    answer: str = ""
    created_at: str
    tools_used: list[str]
    attachment_url: Optional[str] = None


class ChatHistoryResponse(BaseModel):
    chat_id: int
    created_at: str
    title: Optional[str] = None
    questions: list[QuestionDetail]


def _load_history(cur, chat_id: int) -> list:
    """Reconstruct prior turns for a chat so the agent has conversation
    context. Each request is otherwise stateless (see agent.py)."""
    cur.execute(
        "SELECT question_text, answer FROM questions WHERE chat_id = %s ORDER BY created_at ASC",
        (chat_id,),
    )
    messages = []
    for row in cur.fetchall():
        messages.append(HumanMessage(content=row["question_text"]))
        if row["answer"]:
            messages.append(AIMessage(content=row["answer"]))
    return messages[-MAX_HISTORY_MESSAGES:]


@router.post("/chat", response_model=ChatResponseWithToolCalls)
async def chat(
    query: str = Form(...),
    chat_id: Optional[int] = Form(None),
    image: Optional[UploadFile] = File(None),
    current_user: UserOut = Depends(get_current_user),
):
    """
    Send a message to the AI agent. If chat_id is omitted, a new chat is
    created; otherwise the message is appended to that existing chat (which
    must belong to the current user) so a chat can hold many questions.
    An optional image may be attached - it is stored, shown back to the
    user, and passed to a vision-capable model so the assistant can see it.
    """
    query = query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="Query cannot be empty")

    conn = get_db_connection()
    cur = conn.cursor()
    try:
        if chat_id is not None:
            cur.execute(
                "SELECT id FROM chats WHERE id = %s AND user_id = %s", (chat_id, current_user.id)
            )
            if not cur.fetchone():
                raise HTTPException(status_code=404, detail="Chat not found")
        else:
            cur.execute(
                "INSERT INTO chats (user_id, title, created_at) VALUES (%s, %s, NOW()) RETURNING id;",
                (current_user.id, query[:60]),
            )
            chat_id = cur.fetchone()["id"]

        history = _load_history(cur, chat_id)

        image_data_url = None
        stored_filename = None
        original_filename = None
        mime_type = None
        size_bytes = 0

        if image is not None:
            mime_type = image.content_type
            if mime_type not in ALLOWED_IMAGE_TYPES:
                raise HTTPException(
                    status_code=400,
                    detail="Only image attachments (png, jpeg, gif, webp) are allowed",
                )

            contents = await image.read()
            size_bytes = len(contents)
            if size_bytes == 0:
                raise HTTPException(status_code=400, detail="Uploaded image is empty")
            if size_bytes > MAX_IMAGE_BYTES:
                raise HTTPException(status_code=400, detail="Image must be smaller than 5MB")

            ext = os.path.splitext(image.filename or "")[1].lower() or ".bin"
            stored_filename = f"{uuid.uuid4().hex}{ext}"
            with open(os.path.join(UPLOAD_DIR, stored_filename), "wb") as f:
                f.write(contents)

            original_filename = image.filename or stored_filename
            image_data_url = f"data:{mime_type};base64,{base64.b64encode(contents).decode('utf-8')}"

        result = agent.invoke(query, history=history, image_data_url=image_data_url)

        cur.execute(
            "INSERT INTO questions (chat_id, question_text, answer, created_at) "
            "VALUES (%s, %s, %s, NOW()) RETURNING id;",
            (chat_id, query, result["answer"]),
        )
        question_id = cur.fetchone()["id"]

        for tool_call in result["tool_calls"]:
            cur.execute(
                "INSERT INTO tools_used (question_id, tool_name, created_at) VALUES (%s, %s, NOW());",
                (question_id, tool_call["tool_name"]),
            )

        attachment_url = None
        if stored_filename:
            cur.execute(
                "INSERT INTO attachments (question_id, filename, stored_path, mime_type, size_bytes, created_at) "
                "VALUES (%s, %s, %s, %s, %s, NOW());",
                (question_id, original_filename, stored_filename, mime_type, size_bytes),
            )
            attachment_url = f"/uploads/{stored_filename}"

        conn.commit()

        return ChatResponseWithToolCalls(
            chat_id=chat_id,
            question_id=question_id,
            answer=result["answer"],
            tool_calls=result["tool_calls"],
            attachment_url=attachment_url,
        )
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cur.close()
        conn.close()


@router.get("/chats", response_model=list[ChatSummary])
def list_chats(current_user: UserOut = Depends(get_current_user)):
    """List all chat sessions belonging to the current user."""
    try:
        conn = get_db_connection()
        cur = conn.cursor()

        cur.execute(
            """
            SELECT
                c.id as chat_id,
                c.created_at,
                c.title,
                COUNT(q.id) as question_count
            FROM chats c
            LEFT JOIN questions q ON c.id = q.chat_id
            WHERE c.user_id = %s
            GROUP BY c.id, c.created_at, c.title
            ORDER BY c.created_at DESC
            """,
            (current_user.id,),
        )

        chats = cur.fetchall()
        cur.close()
        conn.close()

        return [
            {
                "chat_id": chat["chat_id"],
                "created_at": chat["created_at"].isoformat(),
                "question_count": chat["question_count"],
                "title": chat["title"],
            }
            for chat in chats
        ]

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/chats/{chat_id}", response_model=ChatHistoryResponse)
def get_chat_history(chat_id: int, current_user: UserOut = Depends(get_current_user)):
    """Get the complete history of a specific chat session owned by the current user."""
    try:
        conn = get_db_connection()
        cur = conn.cursor()

        cur.execute(
            "SELECT id, created_at, title FROM chats WHERE id = %s AND user_id = %s",
            (chat_id, current_user.id),
        )
        chat = cur.fetchone()

        if not chat:
            raise HTTPException(status_code=404, detail="Chat not found")

        cur.execute(
            """
            SELECT
                q.id as question_id,
                q.question_text,
                q.answer,
                q.created_at,
                ARRAY_REMOVE(ARRAY_AGG(DISTINCT t.tool_name), NULL) as tools_used,
                MAX(a.stored_path) as attachment_path
            FROM questions q
            LEFT JOIN tools_used t ON q.id = t.question_id
            LEFT JOIN attachments a ON q.id = a.question_id
            WHERE q.chat_id = %s
            GROUP BY q.id, q.question_text, q.answer, q.created_at
            ORDER BY q.created_at ASC
            """,
            (chat_id,),
        )

        questions_data = cur.fetchall()

        questions = []
        for q in questions_data:
            raw_tools = q.get("tools_used") or []
            tools = [str(t) for t in raw_tools if t is not None]
            attachment_path = q.get("attachment_path")

            questions.append(
                {
                    "question_id": q["question_id"],
                    "question_text": q["question_text"],
                    "answer": q["answer"],
                    "created_at": q["created_at"].isoformat(),
                    "tools_used": tools,
                    "attachment_url": f"/uploads/{attachment_path}" if attachment_path else None,
                }
            )

        cur.close()
        conn.close()

        return {
            "chat_id": chat["id"],
            "created_at": chat["created_at"].isoformat(),
            "title": chat["title"],
            "questions": questions,
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
