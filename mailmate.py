"""MailMate 2.2 services migrated from the original Colab notebook.

Operational configuration and credentials are supplied by environment only.
Google Sheets remains the durable processing and sending ledger.
"""
from __future__ import annotations

import base64
import json
import os
import re
import threading
import logging
from datetime import datetime
from email.mime.text import MIMEText
from email.utils import parseaddr
from typing import Any

import numpy as np
from google import genai
from google.genai import types
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from pypdf import PdfReader

from mailmate_config import resolve_env, resolve_generation_model
from mailmate_policy import dry_run_from_env, live_send_enabled, row_is_send_eligible


SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.labels",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.readonly",
]
HEADERS = [
    "Email", "Actual Email", "Bootcamp? (Yes/No)", "Summary", "Response",
    "Response Sent", "Permission", "Gmail Message ID", "Gmail Thread ID",
    "Processing Status", "Last Updated", "Original Email",
]
_RUN_LOCK = threading.Lock()
logger = logging.getLogger("mailmate")


def _required(name: str, *aliases: str) -> str:
    value = resolve_env(name, *aliases)
    if value is None:
        raise RuntimeError(f"Required environment variable {name} is missing")
    return value


def _json_env(name: str) -> list[str]:
    try:
        value = json.loads(_required(name))
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{name} must be a JSON array of strings") from exc
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise RuntimeError(f"{name} must be a JSON array of strings")
    return value


class MailMate:
    def __init__(self) -> None:
        self.account = _required("MAILMATE_GMAIL_ACCOUNT").lower()
        self.spreadsheet_id = _required("MAILMATE_SPREADSHEET_ID", "GOOGLE_SHEETS_ID")
        self.sheet_name = _required("MAILMATE_SHEET_NAME", "GOOGLE_SHEET_NAME")
        self.label_name = _required("MAILMATE_LABEL_NAME")
        self.model_name = resolve_generation_model(_required("MAILMATE_MODEL_NAME"))
        self.embedding_model = _required("MAILMATE_EMBEDDING_MODEL")
        self.signature = _required("MAILMATE_SIGNATURE")
        self.chunk_size = int(_required("MAILMATE_CHUNK_SIZE"))
        self.chunk_overlap = int(_required("MAILMATE_CHUNK_OVERLAP"))
        self.top_k = int(_required("MAILMATE_TOP_K"))
        if self.chunk_size <= self.chunk_overlap or self.chunk_overlap < 0 or self.top_k < 1:
            raise RuntimeError("Invalid MailMate chunking or retrieval configuration")
        self.internal_emails = {item.lower() for item in _json_env("MAILMATE_INTERNAL_EMAILS")}
        self.automated_patterns = _json_env("MAILMATE_AUTOMATED_SENDER_PATTERNS")
        self.dry_run = dry_run_from_env(os.environ.get("MAILMATE_DRY_RUN"))

        token = Credentials(
            token=None,
            refresh_token=_required("GOOGLE_OAUTH_REFRESH_TOKEN", "GOOGLE_REFRESH_TOKEN"),
            token_uri="https://oauth2.googleapis.com/token",
            client_id=_required("GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_CLIENT_ID"),
            client_secret=_required("GOOGLE_OAUTH_CLIENT_SECRET", "GOOGLE_CLIENT_SECRET"),
            scopes=SCOPES,
        )
        self.gmail = build("gmail", "v1", credentials=token, cache_discovery=False)
        self.sheets = build("sheets", "v4", credentials=token, cache_discovery=False)
        self.genai = genai.Client(api_key=_required("GEMINI_API_KEY"))
        profile = self.gmail.users().getProfile(userId="me").execute()
        authenticated_email = profile.get("emailAddress", "").lower()
        if authenticated_email != self.account:
            raise RuntimeError("OAuth refresh token is for a different Gmail account")
        pdf_path = resolve_env(
            "MAILMATE_KNOWLEDGE_PDF", "KNOWLEDGE_BASE_PATH"
        ) or "knowledge_base/MailMate_Bootcamp_Knowledge_Base_v1.2.pdf"
        if not os.path.isfile(pdf_path):
            raise RuntimeError(f"Knowledge PDF not found at configured path: {pdf_path}")
        self.knowledge_chunks = self._load_pdf_chunks(pdf_path)
        self.knowledge_embeddings = np.asarray(
            [self.embed_text(chunk, "RETRIEVAL_DOCUMENT") for chunk in self.knowledge_chunks],
            dtype=np.float32,
        )
        self.label_id = self.get_or_create_label(self.label_name)
        self.setup_sheet()

    def _load_pdf_chunks(self, path: str) -> list[str]:
        knowledge_text = ""
        for page_no, page in enumerate(PdfReader(path).pages, start=1):
            page_text = page.extract_text() or ""
            if page_text.strip():
                knowledge_text += f"\n[Source: {os.path.basename(path)}, page {page_no}]\n{page_text}\n"
        if not knowledge_text.strip():
            raise RuntimeError("No readable text found in the BootCamp PDF")
        chunks: list[str] = []
        start = 0
        while start < len(knowledge_text):
            chunk = knowledge_text[start : start + self.chunk_size].strip()
            if chunk:
                chunks.append(chunk)
            start += self.chunk_size - self.chunk_overlap
        return chunks

    def embed_text(self, text: str, task_type: str) -> np.ndarray:
        result = self.genai.models.embed_content(
            model=self.embedding_model,
            contents=text,
            config=types.EmbedContentConfig(
                task_type=task_type, output_dimensionality=768
            ),
        )
        return np.asarray(result.embeddings[0].values, dtype=np.float32)

    def retrieve_context(self, question: str) -> list[str]:
        query = self.embed_text(question, "RETRIEVAL_QUERY")
        norms = np.linalg.norm(self.knowledge_embeddings, axis=1)
        similarities = (self.knowledge_embeddings @ query) / (
            norms * np.linalg.norm(query) + 1e-10
        )
        return [self.knowledge_chunks[i] for i in np.argsort(similarities)[::-1][: self.top_k]]

    def generate_text(self, prompt: str) -> str:
        response = self.genai.models.generate_content(model=self.model_name, contents=prompt)
        if not response.text:
            raise RuntimeError("Gemini returned an empty response")
        return response.text.strip()

    def norm(self, value: Any) -> str:
        return re.sub(r"\s+", " ", str(value).strip().lower())

    def sheet_get(self, range_name: str) -> list[list[str]]:
        result = self.sheets.spreadsheets().values().get(
            spreadsheetId=self.spreadsheet_id, range=range_name
        ).execute()
        return result.get("values", [])

    def sheet_update(self, row: int, col: str, value: str) -> None:
        self.sheets.spreadsheets().values().update(
            spreadsheetId=self.spreadsheet_id,
            range=f"{self.sheet_name}!{col}{row}",
            valueInputOption="USER_ENTERED",
            body={"values": [[value]]},
        ).execute()

    def sheet_append(self, values: list[str]) -> None:
        self.sheets.spreadsheets().values().append(
            spreadsheetId=self.spreadsheet_id,
            range=f"{self.sheet_name}!A:L",
            valueInputOption="USER_ENTERED",
            insertDataOption="INSERT_ROWS",
            body={"values": [values]},
        ).execute()

    def setup_sheet(self) -> None:
        rows = self.sheet_get(f"{self.sheet_name}!A1:L1")
        if not rows:
            self.sheets.spreadsheets().values().update(
                spreadsheetId=self.spreadsheet_id,
                range=f"{self.sheet_name}!A1:L1",
                valueInputOption="RAW",
                body={"values": [HEADERS]},
            ).execute()
            return
        actual = [self.norm(x) for x in rows[0]]
        expected = [self.norm(x) for x in HEADERS]
        if len(actual) != 12:
            raise RuntimeError("Spreadsheet must have exactly 12 columns")
        if actual[2] not in {"bootcamp?", "bootcamp? (yes/no)"}:
            raise RuntimeError("Invalid Bootcamp column header")
        actual[2] = expected[2]
        if actual != expected:
            raise RuntimeError("Spreadsheet A-L headers do not match MailMate schema")

    def get_or_create_label(self, name: str) -> str:
        labels = self.gmail.users().labels().list(userId="me").execute().get("labels", [])
        for item in labels:
            if item["name"] == name:
                return item["id"]
        result = self.gmail.users().labels().create(
            userId="me",
            body={"name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"},
        ).execute()
        return result["id"]

    @staticmethod
    def header_value(headers: list[dict[str, str]], name: str) -> str:
        return next((h.get("value", "") for h in headers if h.get("name", "").lower() == name.lower()), "")

    @staticmethod
    def decode_body(data: str | None) -> str:
        if not data:
            return ""
        data += "=" * (-len(data) % 4)
        try:
            return base64.urlsafe_b64decode(data).decode("utf-8", errors="replace")
        except Exception:
            return ""

    def extract_message_body(self, payload: dict[str, Any]) -> str:
        plain_parts: list[str] = []
        html_parts: list[str] = []

        def walk(part: dict[str, Any]) -> None:
            mime = part.get("mimeType", "")
            data = part.get("body", {}).get("data")
            if mime == "text/plain" and data:
                plain_parts.append(self.decode_body(data))
            elif mime == "text/html" and data:
                html_parts.append(self.decode_body(data))
            for child in part.get("parts", []):
                walk(child)

        walk(payload)
        if plain_parts:
            return "\n".join(plain_parts).strip()
        if html_parts:
            html = "\n".join(html_parts)
            html = re.sub(r"(?is)<(script|style).*?>.*?</\1>", "", html)
            html = re.sub(r"(?i)<br\s*/?>", "\n", html)
            html = re.sub(r"(?i)</p\s*>", "\n\n", html)
            html = re.sub(r"<[^>]+>", " ", html)
            for old, new in (("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">")):
                html = html.replace(old, new)
            return re.sub(r"[ \t]+", " ", html).strip()
        return ""

    def message_details(self, message: dict[str, Any]) -> dict[str, Any]:
        payload = message.get("payload", {})
        headers = payload.get("headers", [])
        sender = self.header_value(headers, "From")
        from_name, from_email = parseaddr(sender)
        from_email = from_email.lower()
        combined = (from_email + " " + from_name.lower())
        automated_pattern = any(re.search(p, combined, re.I) for p in self.automated_patterns)
        auto_submitted = self.header_value(headers, "Auto-Submitted").strip().lower()
        precedence = self.header_value(headers, "Precedence").strip().lower()
        list_id = self.header_value(headers, "List-Id").strip()
        return {
            "id": message.get("id", ""), "thread_id": message.get("threadId", ""),
            "from_name": from_name, "from_email": from_email,
            "to": self.header_value(headers, "To"), "subject": self.header_value(headers, "Subject"),
            "date": self.header_value(headers, "Date"), "body": self.extract_message_body(payload),
            "internal": from_email in self.internal_emails,
            "automated": automated_pattern or (auto_submitted and auto_submitted != "no")
            or precedence in {"bulk", "list", "junk"} or bool(list_id),
            "display_sender": sender or from_email,
        }

    def get_thread_context(self, thread_id: str) -> list[dict[str, Any]]:
        thread = self.gmail.users().threads().get(userId="me", id=thread_id, format="full").execute()
        details = [self.message_details(m) for m in thread.get("messages", [])]
        # Keep the notebook ordering behavior (RFC date string order).
        return sorted(details, key=lambda item: item.get("date", ""))

    @staticmethod
    def latest_participant_message(conversation: list[dict[str, Any]]) -> dict[str, Any] | None:
        participants = [m for m in conversation if not m["internal"] and not m["automated"]]
        return participants[-1] if participants else None

    def build_thread_transcript(self, conversation: list[dict[str, Any]]) -> str:
        transcript = []
        for index, item in enumerate(conversation, start=1):
            sender_type = "E-CELL TEAM" if item["internal"] else "AUTOMATED PLATFORM" if item["automated"] else "PARTICIPANT"
            transcript.append(f"""\nMESSAGE {index}\nTYPE: {sender_type}\nFROM: {item['display_sender']}\nEMAIL: {item['from_email']}\nDATE: {item['date']}\nSUBJECT: {item['subject']}\n\nBODY:\n{item['body']}\n""")
        return "\n".join(transcript)

    def analyse_conversation(self, conversation: list[dict[str, Any]], latest: dict[str, Any]) -> dict[str, str]:
        transcript = self.build_thread_transcript(conversation)
        knowledge = "\n\n".join(self.retrieve_context(latest["body"] + "\n" + latest["subject"]))
        prompt = f"""
You are MailMate, an email assistant for E-Cell IIT Madras BootCamp.

Your job is to understand the latest participant message in the context
of the COMPLETE email thread and the official BootCamp knowledge base.

IMPORTANT RULES:

1. Read the entire thread, not just the latest message.
2. E-Cell team messages are context. They are NOT the messages to reply to.
3. Automated platform messages are context only. Never reply to them.
4. The latest genuine participant message is the message being analysed.
5. Use previous E-Cell replies, reminders and clarifications to understand
   what has already been communicated.
6. Never contradict information already communicated by the E-Cell team.
7. Use the knowledge base as the source of official BootCamp information.
8. Do not invent dates, deadlines, rules, links, benefits or decisions.
9. If the participant asks for an exception, special permission,
   deadline extension, individual dispute resolution, or something
   requiring an organiser's decision, mark MANUAL REVIEW.
10. If the answer is not supported by the knowledge base or thread,
    mark MANUAL REVIEW.
11. If the email is unrelated to BootCamp, classify it as NO and IGNORE.
12. BootCamp relevance and the need for manual review are separate:
    a relevant email can still require manual review.
13. Do not create a draft for an automated message or an internal message.
14. Draft only a clear, factual and answerable response.

LATEST PARTICIPANT MESSAGE:
From: {latest['from_email']}
Subject: {latest['subject']}
Body:
{latest['body']}

COMPLETE THREAD:
{transcript}

OFFICIAL KNOWLEDGE BASE EXTRACTS:
{knowledge}

Return ONLY valid JSON in this exact structure:

{{
  "classification": "YES" or "NO",
  "status": "DRAFT GENERATED" or "MANUAL REVIEW" or "IGNORED",
  "summary": "Short summary of the participant's latest message",
  "reason": "Reason for manual review or empty string",
  "response": "Email body only, without greeting or signature"
}}

Do not include Markdown fences.
"""
        raw = self.generate_text(prompt)
        match = re.search(r"\{[\s\S]*\}", raw)
        if not match:
            raise ValueError("Gemini did not return valid JSON")
        result = json.loads(match.group())
        classification = str(result.get("classification", "NO")).upper()
        status = str(result.get("status", "MANUAL REVIEW")).upper()
        if classification not in {"YES", "NO"}:
            classification = "NO"
        if status not in {"DRAFT GENERATED", "MANUAL REVIEW", "IGNORED"}:
            status = "MANUAL REVIEW"
        return {"classification": classification, "status": status,
                "summary": str(result.get("summary", "")), "reason": str(result.get("reason", "")),
                "response": str(result.get("response", ""))}

    def format_email_response(self, response: str, name: str) -> str:
        text = (response or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        text = re.sub(r"^```(?:text)?\s*|\s*```$", "", text, flags=re.I).strip()
        text = re.sub(r"(?im)^\s*(?:dear\s+[^,\n]+|hello(?:\s+[^,\n]+)?|hi(?:\s+[^,\n]+)?)\s*,?\s*\n+", "", text).strip()
        text = re.sub(r"(?ims)\n*\b(?:best regards|warm regards|kind regards|regards|sincerely|best)\b\s*,?.*$", "", text).strip()
        text = re.sub(r"(?im)^\s*(?:mailmate|official email assistant.*|ai email assistant.*)\s*$", "", text).strip()
        paragraphs = [re.sub(r"[ \t]+", " ", p).strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        if not paragraphs:
            return ""
        paragraph_text = "\n\n".join(paragraphs)
        return f"Dear {name},\n\n{paragraph_text}{self.signature}"

    @staticmethod
    def clean_person_name(name: str, email: str) -> str:
        candidate = (name or "").strip()
        if not candidate or "@" in candidate:
            candidate = email.split("@")[0].replace(".", " ").replace("_", " ")
        candidate = re.sub(r"\s+", " ", candidate).strip()
        first = candidate.split()[0] if candidate else "there"
        return first[0].upper() + first[1:] if first else "there"

    def get_sheet_records(self) -> list[dict[str, Any]]:
        rows = self.sheet_get(f"{self.sheet_name}!A2:L")
        records = []
        for row_number, raw in enumerate(rows, start=2):
            row = raw + [""] * (12 - len(raw))
            records.append({"row": row_number, "recipient": row[1].strip(), "response": row[4],
                "sent": row[5].strip().upper(), "permission": row[6].strip().upper(),
                "message_id": row[7].strip(), "thread_id": row[8].strip(), "status": row[9].strip().upper()})
        return records

    def get_message_ids_from_sheet(self) -> set[str]:
        return {row[0].strip() for row in self.sheet_get(f"{self.sheet_name}!H2:H") if row and row[0].strip()}

    def reconcile_unsafe_legacy_rows(self) -> None:
        for item in self.get_sheet_records():
            if item["sent"] == "YES" or not item["message_id"]:
                continue
            try:
                original = self.gmail.users().messages().get(userId="me", id=item["message_id"], format="full").execute()
                details = self.message_details(original)
                if details["internal"] or details["automated"]:
                    self.sheet_update(item["row"], "E", "")
                    self.sheet_update(item["row"], "G", "No")
                    self.sheet_update(item["row"], "J", "IGNORED - INTERNAL/AUTOMATED MESSAGE")
            except Exception:
                # Reconciliation failure never makes a row eligible to send.
                continue

    def get_labelled_messages(self) -> list[dict[str, str]]:
        refs: list[dict[str, str]] = []
        page_token = None
        while True:
            response = self.gmail.users().messages().list(userId="me", labelIds=[self.label_id], maxResults=100, pageToken=page_token).execute()
            refs.extend(response.get("messages", []))
            page_token = response.get("nextPageToken")
            if not page_token:
                return refs

    def process_incoming_emails(self) -> int:
        self.reconcile_unsafe_legacy_rows()
        processed = self.get_message_ids_from_sheet()
        refs = self.get_labelled_messages()
        thread_ids = list(dict.fromkeys(item["threadId"] for item in refs if item.get("threadId")))
        new_count = 0
        for thread_id in thread_ids:
            conversation = self.get_thread_context(thread_id)
            latest = self.latest_participant_message(conversation) if conversation else None
            if latest is None or latest["id"] in processed:
                continue
            analysis = self.analyse_conversation(conversation, latest)
            if analysis["classification"] == "NO" or analysis["status"] == "IGNORED":
                processed.add(latest["id"])
                continue
            response = ""
            if analysis["status"] == "DRAFT GENERATED":
                response = self.format_email_response(analysis["response"], self.clean_person_name(latest["from_name"], latest["from_email"]))
            status = "DRAFT GENERATED" if analysis["status"] == "DRAFT GENERATED" and response else "MANUAL REVIEW - " + (analysis["reason"] or "Requires organiser review.")
            self.sheet_append([
                latest["from_name"] or latest["from_email"], latest["from_email"],
                "Yes" if analysis["classification"] == "YES" else "No", analysis["summary"], response,
                "No", "No", latest["id"], thread_id, status,
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"), latest["body"][:30000],
            ])
            processed.add(latest["id"])
            new_count += 1
        return new_count

    def send_permitted_emails(self, dry_run: bool | None = None) -> dict[str, int | bool]:
        if dry_run is None:
            dry_run = self.dry_run
        sent_count = eligible_count = 0
        for item in self.get_sheet_records():
            row = item["row"]
            # Fail closed: only an explicit Column G YES is approval.
            if not row_is_send_eligible(
                permission=item["permission"], sent=item["sent"], status=item["status"],
                recipient=item["recipient"], message_id=item["message_id"], thread_id=item["thread_id"],
            ):
                continue
            original = self.gmail.users().messages().get(userId="me", id=item["message_id"], format="full").execute()
            details = self.message_details(original)
            if details["internal"] or details["automated"] or details["from_email"] != item["recipient"].lower():
                continue
            latest_response = self.sheet_get(f"{self.sheet_name}!E{row}")
            body = latest_response[0][0].strip() if latest_response and latest_response[0] else ""
            if not body or not re.search(r"(?m)^Dear .+,\s*$", body) or not body.rstrip().endswith(self.signature.strip()):
                continue
            conversation = self.get_thread_context(item["thread_id"])
            latest = self.latest_participant_message(conversation)
            if latest is None or latest["id"] != item["message_id"]:
                self.sheet_update(row, "J", "MANUAL REVIEW - NEWER THREAD MESSAGE")
                continue
            eligible_count += 1
            if not live_send_enabled(dry_run):
                continue
            # Re-read the approval and send markers immediately before claim.
            # The Sheet remains the human approval source of truth.
            permission_now = self.sheet_get(f"{self.sheet_name}!G{row}")
            sent_now = self.sheet_get(f"{self.sheet_name}!F{row}")
            status_now = self.sheet_get(f"{self.sheet_name}!J{row}")
            if not permission_now or not permission_now[0] or permission_now[0][0].strip().upper() != "YES":
                continue
            if sent_now and sent_now[0] and sent_now[0][0].strip().upper() == "YES":
                continue
            if not status_now or not status_now[0] or status_now[0][0].strip().upper() != "DRAFT GENERATED":
                continue
            # Claim durably before Gmail send. A crash or ambiguous API result
            # leaves this row blocked from automatic retry.
            self.sheet_update(row, "J", "SENDING")
            self.sheet_update(row, "K", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            try:
                headers = original.get("payload", {}).get("headers", [])
                rfc_id = self.header_value(headers, "Message-ID")
                references = self.header_value(headers, "References")
                if rfc_id:
                    references = (references + " " + rfc_id).strip()
                subject = details["subject"]
                if not subject.lower().startswith("re:"):
                    subject = "Re: " + subject
                mime = MIMEText(body, "plain", "utf-8")
                mime["to"] = item["recipient"]
                mime["subject"] = subject
                if rfc_id:
                    mime["In-Reply-To"] = rfc_id
                if references:
                    mime["References"] = references
                raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()
                self.gmail.users().messages().send(userId="me", body={"raw": raw, "threadId": item["thread_id"]}).execute()
                self.sheet_update(row, "F", "Yes")
                self.sheet_update(row, "J", "SENT - " + datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                self.sheet_update(row, "K", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                sent_count += 1
            except Exception:
                try:
                    self.sheet_update(row, "J", "SEND STATUS UNKNOWN - CHECK GMAIL SENT")
                finally:
                    # Never retry an ambiguous send automatically.
                    continue
        return {"dry_run": dry_run, "eligible": eligible_count, "sent": sent_count}

    def hourly_run(self) -> dict[str, Any]:
        logger.info("MailMate run started (dry_run=%s)", self.dry_run)
        processed = self.process_incoming_emails()
        logger.info("MailMate Gmail processing finished (processed=%d)", processed)
        sending = self.send_permitted_emails()
        logger.info(
            "MailMate sending stage finished (dry_run=%s, eligible=%d, sent=%d)",
            sending["dry_run"],
            sending["eligible"],
            sending["sent"],
        )
        return {"processed": processed, **sending}


def acquire_run_lock() -> bool:
    return _RUN_LOCK.acquire(blocking=False)


def release_run_lock() -> None:
    _RUN_LOCK.release()
