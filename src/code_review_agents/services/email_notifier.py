"""SMTP email notifier mirroring SmtpEmailService from the reference project."""

from __future__ import annotations

import html
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from code_review_agents.config import AppSettings
from code_review_agents.models import EmailNotificationResult


class SmtpEmailService:
    """Sends the approved PR review report over SMTP (with DryRun support)."""

    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings

    def send_review_email(
        self,
        subject: str,
        markdown_body: str,
        pr_comment_url: str | None = None,
    ) -> EmailNotificationResult:
        if self.settings.smtp_dry_run:
            recipient = self.settings.smtp_to_email or "(tanımsız)"
            return EmailNotificationResult(
                sent=False,
                status_message=f"[DRY-RUN] E-posta gönderimi simüle edildi -> Alıcı: {recipient}, Konu: {subject}",
            )

        if not (
            self.settings.smtp_host
            and self.settings.smtp_from_email
            and self.settings.smtp_to_email
        ):
            raise ValueError(
                "SMTP ayarları (SMTP_HOST, SMTP_FROM_EMAIL, SMTP_TO_EMAIL) eksik."
            )

        recipients = [
            r.strip()
            for r in self.settings.smtp_to_email.replace(";", ",").split(",")
            if r.strip()
        ]
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = f"{self.settings.smtp_from_name} <{self.settings.smtp_from_email}>"
        msg["To"] = ", ".join(recipients)

        pr_link_text = f"\n\nGitHub PR Yorumu: {pr_comment_url}" if pr_comment_url else ""
        pr_link_html = (
            f'<p><strong>GitHub PR Yorumu:</strong> '
            f'<a href="{html.escape(pr_comment_url)}">{html.escape(pr_comment_url)}</a></p>'
            if pr_comment_url
            else ""
        )

        text_part = MIMEText(f"{markdown_body}{pr_link_text}", "plain", "utf-8")
        html_part = MIMEText(
            f"""<html><body style="font-family: -apple-system, BlinkMacSystemFont, sans-serif; color: #1f2937;">
            <h2>AI Code Review Raporu (Lead Agent Onaylı)</h2>
            {pr_link_html}
            <pre style="white-space: pre-wrap; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px;">{html.escape(markdown_body)}</pre>
            </body></html>""",
            "html",
            "utf-8",
        )
        msg.attach(text_part)
        msg.attach(html_part)

        if self.settings.smtp_use_ssl:
            with smtplib.SMTP_SSL(self.settings.smtp_host, self.settings.smtp_port, timeout=30) as smtp:
                if self.settings.smtp_username:
                    smtp.login(self.settings.smtp_username, self.settings.smtp_password)
                smtp.sendmail(self.settings.smtp_from_email, recipients, msg.as_string())
        else:
            with smtplib.SMTP(self.settings.smtp_host, self.settings.smtp_port, timeout=30) as smtp:
                smtp.starttls()
                if self.settings.smtp_username:
                    smtp.login(self.settings.smtp_username, self.settings.smtp_password)
                smtp.sendmail(self.settings.smtp_from_email, recipients, msg.as_string())

        return EmailNotificationResult(
            sent=True,
            status_message=f"PR yorumu e-posta ile başarıyla gönderildi -> {', '.join(recipients)}",
        )
