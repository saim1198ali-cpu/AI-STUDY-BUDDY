from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0006_map_help"),
    ]

    operations = [
        migrations.AddField(
            model_name="book",
            name="paper_weightage",
            field=models.TextField(
                blank=True,
                help_text="Optional. How many parts of a whole-book question paper each unit gets, e.g. the chapter-wise marks of the FBISE scheme of studies. One line per unit:  unit number, weight   (e.g.  1, 10  then  2, 14). Only the proportions matter. Leave empty and the questions are shared in proportion to the size of each unit in the book.",
                verbose_name="Paper weightage (FBISE)",
            ),
        ),
    ]
