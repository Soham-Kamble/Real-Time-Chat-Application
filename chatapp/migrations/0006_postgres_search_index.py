from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVector
from django.db import migrations


def search_index():
    return GinIndex(SearchVector("message_content", config="simple"), name="chat_message_search_gin")


def add_index(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.add_index(apps.get_model("chatapp", "ChatMessage"), search_index())


def remove_index(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.remove_index(apps.get_model("chatapp", "ChatMessage"), search_index())


class Migration(migrations.Migration):
    dependencies = [("chatapp", "0005_chatroom_is_private_mention_roominvite_and_more")]

    # SQLite uses a substring search, so its schema does not include this index.
    operations = [migrations.RunPython(add_index, remove_index)]
