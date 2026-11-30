from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


class AccountTests(TestCase):
    def test_registration_signs_in_and_redirects_to_rooms(self):
        response = self.client.post(reverse("register"), {
            "username": "tester",
            "email": "tester@example.com",
            "password1": "a-long-test-passphrase",
            "password2": "a-long-test-passphrase",
        })
        self.assertRedirects(response, reverse("index"))
        user = get_user_model().objects.get(username="tester")
        self.assertEqual(user.email, "tester@example.com")
        self.assertEqual(self.client.session["_auth_user_id"], str(user.pk))

    def test_invalid_login_renders_error_and_valid_login_honors_next(self):
        user = get_user_model().objects.create_user(username="tester", password="a-long-test-passphrase")
        url = reverse("login")
        response = self.client.post(url, {"username": user.username, "password": "wrong"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Please enter a correct username and password")
        destination = reverse("create_room")
        response = self.client.post(url, {
            "username": user.username,
            "password": "a-long-test-passphrase",
            "next": destination,
        })
        self.assertRedirects(response, destination)

    def test_logout_requires_post(self):
        self.client.force_login(get_user_model().objects.create_user(username="tester"))
        url = reverse("logout")
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertRedirects(self.client.post(url), reverse("login"))
        self.assertNotIn("_auth_user_id", self.client.session)
