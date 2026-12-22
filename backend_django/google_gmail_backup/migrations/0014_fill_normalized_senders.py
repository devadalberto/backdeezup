from django.db import migrations, models

import google_gmail_backup.models


def fill(apps, schema_editor):
    """Rows saved with update_fields kept a blank from_email_normalized, so protected senders missed them."""
    Message = apps.get_model("google_gmail_backup", "GmailMessage")
    batch = []
    rows = Message.objects.filter(from_email_normalized="").exclude(from_address="")
    for m in rows.only("id", "from_address").iterator(chunk_size=2000):
        a = m.from_address
        a = a.split("<")[-1].strip("> ") if "<" in a else a.strip()
        m.from_email_normalized = a.lower()[:320]
        batch.append(m)
        if len(batch) == 2000:
            Message.objects.bulk_update(batch, ["from_email_normalized"])
            batch = []
    if batch:
        Message.objects.bulk_update(batch, ["from_email_normalized"])


class Migration(migrations.Migration):
    dependencies = [("google_gmail_backup", "0013_suggestedrule")]

    operations = [
        migrations.AlterField(
            model_name="cleanupauditlog",
            name="affected_gmail_ids",
            field=models.JSONField(
                default=list,
                help_text="Affected Gmail message IDs: all of them for real trash runs, the first 100 otherwise",
                validators=[google_gmail_backup.models._validate_list_of_strings],
            ),
        ),
        migrations.RunPython(fill, migrations.RunPython.noop),
    ]
