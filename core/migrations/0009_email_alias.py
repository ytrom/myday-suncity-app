from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0008_push_subscription"),
    ]

    operations = [
        migrations.CreateModel(
            name="EmailAlias",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("email", models.EmailField(max_length=254, unique=True)),
                ("user_id", models.IntegerField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
        ),
    ]
