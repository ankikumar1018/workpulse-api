import asyncio
import getpass
from uuid import uuid4

from sqlalchemy import select

from app.api.security import hash_password
from app.domain.enums import OrganizationStatus
from app.infrastructure.db.models import Organization, User
from app.infrastructure.db.session import async_session_maker


async def main():
    print("=== WorkPulse First Administrator Setup ===")

    email = input("Administrator email: ").strip().lower()
    password = getpass.getpass("Administrator password: ")
    confirm = getpass.getpass("Confirm password: ")

    if not email or "@" not in email:
        raise ValueError("Enter a valid email address.")

    if len(password) < 8:
        raise ValueError("Password must contain at least 8 characters.")

    if password != confirm:
        raise ValueError("Passwords do not match.")

    org_name = input("Organization name: ").strip()
    org_slug = input("Organization slug (e.g. workpulse): ").strip().lower()

    if not org_name or not org_slug:
        raise ValueError("Organization name and slug are required.")

    async with async_session_maker() as session:
        async with session.begin():
            existing_user = await session.scalar(
                select(User).where(User.email == email)
            )
            if existing_user:
                raise ValueError("This email already exists.")

            existing_org = await session.scalar(
                select(Organization).where(Organization.slug == org_slug)
            )
            if existing_org:
                raise ValueError("This organization slug already exists.")

            organization = Organization(
                id=uuid4(),
                name=org_name,
                slug=org_slug,
                status=OrganizationStatus.ACTIVE,
            )
            session.add(organization)
            await session.flush()

            admin = User(
                id=uuid4(),
                organization_id=organization.id,
                email=email,
                password_hash=hash_password(password),
                role="admin",
                status="active",
            )
            session.add(admin)

    print("\nAdministrator created successfully.")
    print(f"Email: {email}")
    print(f"Organization: {org_name}")
    print("Role: admin")
    print("Status: active")


if __name__ == "__main__":
    asyncio.run(main())
