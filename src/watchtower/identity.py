"""WorkOS identity boundary used by onboarding and account management."""

from collections.abc import Sequence
from typing import Protocol

from workos import WorkOSClient


class IdentityProvider(Protocol):
    def login_url(self, *, state: str) -> str: ...

    def authenticate(self, *, code: str, invitation_token: str | None) -> object: ...

    def memberships(
        self, *, user_id: str | None = None, organization_id: str | None = None
    ) -> Sequence[object]: ...

    def create_organization(self, *, name: str, user_id: str) -> str: ...

    def add_membership(self, *, user_id: str, organization_id: str, role: str) -> None: ...

    def refresh_session(self, *, refresh_token: str, organization_id: str) -> object: ...

    def logout_url(self, *, session_id: str, return_to: str) -> str: ...

    def send_invitation(
        self, *, email: str, organization_id: str, role: str, inviter_user_id: str
    ) -> object: ...

    def invitation(self, invitation_token: str) -> object: ...

    def update_membership_role(self, *, membership_id: str, role: str) -> None: ...

    def remove_membership(self, membership_id: str) -> None: ...


class WorkOSIdentityProvider:
    def __init__(
        self,
        api_key: str,
        client_id: str,
        redirect_uri: str,
        cookie_password: str,
    ):
        self.client = WorkOSClient(api_key=api_key, client_id=client_id)
        self.redirect_uri = redirect_uri
        self.cookie_password = cookie_password

    def login_url(self, *, state: str) -> str:
        return self.client.user_management.get_authorization_url(
            provider="authkit", redirect_uri=self.redirect_uri, state=state
        )

    def authenticate(self, *, code: str, invitation_token: str | None) -> object:
        return self.client.user_management.authenticate_with_code(
            code=code,
            invitation_token=invitation_token,
            session={"seal_session": True, "cookie_password": self.cookie_password},
        )

    def memberships(
        self, *, user_id: str | None = None, organization_id: str | None = None
    ) -> Sequence[object]:
        result = self.client.user_management.list_organization_memberships(
            user_id=user_id,
            organization_id=organization_id,
            statuses=["active", "pending"],
            limit=100,
        )
        return list(result)

    def create_organization(self, *, name: str, user_id: str) -> str:
        organization = self.client.organizations.create_organization(
            name=name,
            external_id=f"watchtower-user-{user_id}",
            idempotency_key=f"watchtower-onboard-{user_id}",
        )
        return organization.id

    def add_membership(self, *, user_id: str, organization_id: str, role: str) -> None:
        self.client.user_management.create_organization_membership(
            user_id=user_id, organization_id=organization_id, role_slug=role
        )

    def refresh_session(self, *, refresh_token: str, organization_id: str) -> object:
        return self.client.user_management.authenticate_with_refresh_token(
            refresh_token=refresh_token,
            organization_id=organization_id,
            session={"seal_session": True, "cookie_password": self.cookie_password},
        )

    def logout_url(self, *, session_id: str, return_to: str) -> str:
        return self.client.user_management.get_logout_url(
            session_id=session_id, return_to=return_to
        )

    def send_invitation(
        self, *, email: str, organization_id: str, role: str, inviter_user_id: str
    ) -> object:
        return self.client.user_management.send_invitation(
            email=email,
            organization_id=organization_id,
            role_slug=role,
            inviter_user_id=inviter_user_id,
        )

    def invitation(self, invitation_token: str) -> object:
        return self.client.user_management.find_invitation_by_token(invitation_token)

    def update_membership_role(self, *, membership_id: str, role: str) -> None:
        self.client.user_management.update_organization_membership(
            organization_membership_id=membership_id, role_slug=role
        )

    def remove_membership(self, membership_id: str) -> None:
        self.client.user_management.delete_organization_membership(membership_id)
