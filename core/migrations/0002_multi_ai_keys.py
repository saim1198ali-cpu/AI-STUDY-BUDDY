from django.db import migrations, models


def move_key(apps, schema_editor):
    S = apps.get_model("core", "AISetting")
    for s in S.objects.all():
        if s.api_key and s.provider == "gemini" and not s.gemini_key:
            s.gemini_key = s.api_key
        elif s.api_key and s.provider == "groq" and not s.groq_key:
            s.groq_key = s.api_key
        s.save()


class Migration(migrations.Migration):
    dependencies = [("core", "0001_initial")]
    operations = [
        migrations.AddField("aisetting", "gemini_key", models.CharField(blank=True, max_length=300, verbose_name="Gemini key", help_text="Free at aistudio.google.com -> Get API key.")),
        migrations.AddField("aisetting", "groq_key", models.CharField(blank=True, max_length=300, verbose_name="Groq key", help_text="Free at console.groq.com -> API Keys. Adding it makes the app far more reliable.")),
        migrations.AlterField("aisetting", "api_key", models.CharField(blank=True, editable=False, max_length=300)),
        migrations.AlterField("aisetting", "provider", models.CharField(choices=[("gemini", "Google Gemini"), ("groq", "Groq"), ("ollama", "Ollama (local, no key)")], default="gemini", max_length=10, verbose_name="Main AI (tried first)", help_text="If the main AI is busy or rate-limited, the other one with a key is used automatically.")),
        migrations.RunPython(move_key, migrations.RunPython.noop),
    ]
