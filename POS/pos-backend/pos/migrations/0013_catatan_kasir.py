import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    """Catatan kejadian tablet kasir untuk dibaca pemilik (10 Des 2026)."""

    dependencies = [("pos", "0012_nota_tinjau_bukti")]

    operations = [
        migrations.CreateModel(
            name="CatatanKasir",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("device_code", models.CharField(db_index=True, max_length=3)),
                ("waktu", models.DateTimeField(db_index=True)),
                ("jenis", models.CharField(db_index=True, max_length=40)),
                ("data", models.JSONField(blank=True, default=dict)),
                ("diterima", models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={"db_table": "catatan_kasir", "ordering": ["-waktu", "-id"]},
        ),
    ]
