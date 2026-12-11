from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('media', '0030_story_storyview'),
    ]

    operations = [
        migrations.AddField(
            model_name='story',
            name='overlays',
            field=models.JSONField(blank=True, default=list),
        ),
    ]
