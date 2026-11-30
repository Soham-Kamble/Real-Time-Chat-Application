from django import forms

from .models import ChatRoom


class ChatRoomForm(forms.ModelForm):
    class Meta:
        model = ChatRoom
        fields = ["name", "is_private"]
        widgets = {"name": forms.TextInput(attrs={"placeholder": "e.g. Design studio"})}
        labels = {"is_private": "Private room"}
        help_texts = {"is_private": "Only the people you invite can join this room."}


class InviteForm(forms.Form):
    username = forms.CharField(max_length=150, widget=forms.TextInput(attrs={
        "placeholder": "Username", "autocomplete": "off",
    }))
