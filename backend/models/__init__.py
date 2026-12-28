"""Database tables and shared data schemas."""

from backend.models.application import Application, ApplicationEvent
from backend.models.assist import (
    AnswerWording,
    AutopilotSetting,
    FormModelSetting,
    OpenQuestion,
    PrepareRequest,
    StoredAnswer,
)
from backend.models.base import Base
from backend.models.document import TailoredDocument
from backend.models.job import HostBudget, Job, JobMatch, JobSource, SearchPlanItem
from backend.models.operation import DocumentOperation
from backend.models.session import BrowserSession
from backend.models.user import SearchSettings, SiteCredential, UserProfile
from backend.models.gmail import (
    GmailCredential,
    GmailMessage,
    ApplicationCorrespondence,
)

__all__ = [
    "Base",
    "StoredAnswer",
    "AnswerWording",
    "AutopilotSetting",
    "OpenQuestion",
    "PrepareRequest",
    "FormModelSetting",
    "UserProfile",
    "SearchSettings",
    "JobSource",
    "Job",
    "JobMatch",
    "HostBudget",
    "SearchPlanItem",
    "TailoredDocument",
    "DocumentOperation",
    "Application",
    "ApplicationEvent",
    "BrowserSession",
    "SiteCredential",
    "GmailCredential",
    "GmailMessage",
    "ApplicationCorrespondence",
]
