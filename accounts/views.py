from django.contrib.auth import authenticate
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework import status
from rest_framework.status import HTTP_400_BAD_REQUEST, HTTP_205_RESET_CONTENT, HTTP_200_OK
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView, Response
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from django.contrib.auth.models import User
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework_simplejwt.tokens import RefreshToken, AccessToken
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken, BlacklistedToken
from rest_framework.decorators import api_view, permission_classes
from .tokens import account_activation_token
from django.contrib.auth import get_user_model
from .models import Profile, PlanChoices, SecurityCode
from urllib.parse import quote
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_encode, urlsafe_base64_decode
from urllib.parse import unquote
from media.models import MediaProfile
from media.Serializers import MediaProfileSerializer
import os
import re
import secrets
import string
from django.core.mail import EmailMultiAlternatives
from django.conf import settings
from django.utils import timezone
from datetime import timedelta


# ---------------------------
# Helpers
# ---------------------------
OTP_MAX_ATTEMPTS = 5
OTP_LOCK_SECONDS = 15 * 60


def _generate_otp(length=6):
    """Cryptographically secure numeric OTP."""
    return ''.join(secrets.choice(string.digits) for _ in range(length))


def _otp_attempt_key(user, purpose):
    return f"otp-attempts:{user.pk}:{purpose}"


def _password_error(password):
    """Shared password policy: >=8 chars with a letter and a number."""
    password = password or ""
    if len(password) < 8:
        return "Password must be at least 8 characters"
    if not re.search(r'[A-Za-z]', password):
        return "Password must contain at least one letter"
    if not re.search(r'[0-9]', password):
        return "Password must contain at least one number"
    return None


def _valid_email(value):
    try:
        validate_email(value)
        return True
    except ValidationError:
        return False


def _create_security_code(user, purpose, expiry_minutes=15):
    SecurityCode.objects.filter(user=user, purpose=purpose, used=False).update(used=True)
    code = _generate_otp()
    expires = timezone.now() + timedelta(minutes=expiry_minutes)
    SecurityCode.objects.create(user=user, code=code, purpose=purpose, expires_at=expires)
    # A fresh code resets the brute-force counter.
    cache.delete(_otp_attempt_key(user, purpose))
    return code


def _verify_security_code(user, code, purpose):
    try:
        code = str(code or "").strip()
        attempt_key = _otp_attempt_key(user, purpose)
        attempts = int(cache.get(attempt_key, 0) or 0)
        if attempts >= OTP_MAX_ATTEMPTS:
            return False, "Too many incorrect attempts. Request a new code."

        sc = SecurityCode.objects.filter(
            user=user, purpose=purpose, used=False
        ).order_by('-created_at').first()
        if not sc:
            return False, "No verification code found. Request a new one."
        if sc.expires_at < timezone.now():
            return False, "Code expired. Request a new one."
        if not secrets.compare_digest(str(sc.code), code):
            cache.set(attempt_key, attempts + 1, timeout=OTP_LOCK_SECONDS)
            remaining = OTP_MAX_ATTEMPTS - (attempts + 1)
            if remaining <= 0:
                return False, "Too many incorrect attempts. Request a new code."
            return False, f"Incorrect code. {remaining} attempt(s) remaining."
        cache.delete(attempt_key)
        sc.used = True
        sc.save(update_fields=["used"])
        return True, "ok"
    except Exception:
        return False, "Verification failed."


def _mask_email(email):
    if not email or "@" not in email:
        return None
    local, domain = email.split("@", 1)
    if len(local) <= 1:
        masked_local = local[0] + "***"
    else:
        visible = max(1, len(local) // 10)
        masked_local = local[:visible] + "***"
    return f"{masked_local}@{domain}"


def _set_auth_cookies(response, access_token, refresh_token):
    production = not settings.DEBUG
    cookie_secure = production
    cookie_samesite = "None" if production else "Lax"
    access_max_age = int(os.environ.get("JWT_ACCESS_TOKEN_LIFETIME_MINUTES", 15)) * 60
    refresh_max_age = int(os.environ.get("JWT_REFRESH_TOKEN_LIFETIME_DAYS", 30)) * 86400
    response.set_cookie(
        key="access_token", value=access_token, httponly=True,
        secure=cookie_secure, samesite=cookie_samesite, max_age=access_max_age, path="/",
    )
    response.set_cookie(
        key="refresh_token", value=refresh_token, httponly=True,
        secure=cookie_secure, samesite=cookie_samesite, max_age=refresh_max_age, path="/",
    )
    response.set_cookie(
        key="authenticated", value="true", httponly=False,
        secure=cookie_secure, samesite=cookie_samesite, max_age=access_max_age, path="/",
    )


def _blacklist_all_for_user(user):
    for token in OutstandingToken.objects.filter(user=user):
        BlacklistedToken.objects.get_or_create(token=token)


def _clear_auth_cookies(response):
    production = not settings.DEBUG
    response.delete_cookie("access_token", path="/", samesite="None" if production else "Lax", secure=production)
    response.delete_cookie("refresh_token", path="/", samesite="None" if production else "Lax", secure=production)
    response.delete_cookie("authenticated", path="/", samesite="None" if production else "Lax", secure=production)


def _send_code_email(user, code, subject, purpose_label, to_email=None):
    recipient = to_email or user.email
    text_content = (
        f"Your Kreektube {purpose_label} code is: {code}\n\n"
        f"This code expires in 15 minutes. If you didn't request this, ignore this email."
    )
    html_content = f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px; margin: auto; padding: 24px; border: 1px solid #eee; border-radius: 8px;">
        <h2 style="color: #1a1a1a;">Kreektube</h2>
        <p>Your <strong>{purpose_label}</strong> verification code is:</p>
        <p style="text-align: center; margin: 32px 0; font-size: 32px; font-weight: bold; letter-spacing: 8px; color: #ff3d3d;">{code}</p>
        <p style="font-size: 13px; color: #666;">This code expires in 15 minutes. If you didn't request this, you can safely ignore this email.</p>
        <hr style="border: none; border-top: 1px solid #eee; margin: 24px 0;">
        <p style="font-size: 12px; color: #999;">— The Kreektube Team</p>
    </div>
    """
    try:
        email_message = EmailMultiAlternatives(
            subject=subject, body=text_content,
            from_email=settings.DEFAULT_FROM_EMAIL, to=[recipient],
        )
        email_message.attach_alternative(html_content, "text/html")
        email_message.send(fail_silently=False)
    except Exception as e:
        import logging
        logging.getLogger(__name__).error(f"Failed to send email to {recipient}: {e}")


# ---------------------------
# Auth Views (unchanged from before, abbreviated)
# ---------------------------
class VerifyEmailView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, uidb64=None, token=None):
        # Support both the path-style link (older emails) and the query-style
        # link emitted by the frontend verify page.
        uidb64 = uidb64 or request.query_params.get("uid")
        token = token or request.query_params.get("token")
        new_email = (request.query_params.get("new_email") or "").strip().lower()

        if not uidb64 or not token:
            return Response({"error": "Missing verification token"}, status=400)

        try:
            uid = force_str(urlsafe_base64_decode(uidb64))
            user = User.objects.get(pk=uid)
        except (TypeError, ValueError, OverflowError, User.DoesNotExist):
            return Response({"error": "Invalid verification link"}, status=400)

        if not default_token_generator.check_token(user, token):
            return Response({"error": "Invalid or expired token"}, status=400)

        if new_email:
            if not _valid_email(new_email):
                return Response({"error": "Invalid email address"}, status=400)
            if User.objects.filter(email__iexact=new_email).exclude(pk=user.pk).exists():
                return Response({"error": "That email is already in use"}, status=400)
            user.email = new_email
            user.save(update_fields=["email"])
            return Response({"success": "Email updated successfully!"}, status=200)

        # Registration / generic address verification.
        profile, _ = Profile.objects.get_or_create(user=user)
        if not profile.is_verified:
            profile.is_verified = True
            profile.save(update_fields=["is_verified"])
        return Response({"success": "Email verified successfully!"}, status=200)


class JWTRegisterView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def post(self, request):
        email = (request.data.get("email") or "").strip().lower()
        username = (request.data.get("username") or "").strip()
        password = request.data.get("password")
        if not email or not username or not password:
            return Response({"error": "Email, username, and password are required"}, status=400)

        if not _valid_email(email):
            return Response({"error": "Enter a valid email address"}, status=400)

        # Username validation: 3-30 chars, alphanumeric + underscores only
        if len(username) < 3:
            return Response({"error": "Username must be at least 3 characters"}, status=400)
        if len(username) > 30:
            return Response({"error": "Username must be 30 characters or fewer"}, status=400)
        if not re.match(r'^[a-zA-Z0-9_]+$', username):
            return Response({"error": "Username can only contain letters, numbers, and underscores"}, status=400)

        password_error = _password_error(password)
        if password_error:
            return Response({"error": password_error}, status=400)

        if User.objects.filter(username=username).exists() or User.objects.filter(email__iexact=email).exists():
            return Response({"message": "If an account exists, a verification email has been sent"}, status=200)
        user = User.objects.create_user(username=username, email=email, password=password, is_active=True)
        Profile.objects.get_or_create(user=user)
        MediaProfile.objects.get_or_create(user=user)
        uidb64 = urlsafe_base64_encode(force_bytes(user.pk)).rstrip("=")
        token = default_token_generator.make_token(user)
        verify_url = f"{settings.FRONTEND_URL}/verify-email?uid={uidb64}&token={quote(token, safe='')}"
        try:
            subject = "Verify your Kreektube email"
            text_content = (
                f"Hi {username},\n\n"
                f"Confirm your email address to finish setting up your Kreektube account:\n\n"
                f"{verify_url}\n\n"
                f"If you didn't create this account, you can ignore this email.\n\n"
                f"— The Kreektube Team"
            )
            html_content = f"""
            <div style="font-family: Arial, sans-serif; max-width: 480px; margin: auto; padding: 24px; border: 1px solid #eee; border-radius: 8px;">
                <h2 style="color: #1a1a1a;">Kreektube</h2>
                <p>Hi {username},</p>
                <p>Confirm your email address to finish setting up your Kreektube account.</p>
                <p style="text-align: center; margin: 32px 0;">
                    <a href="{verify_url}" style="background-color: #ff3d3d; color: #fff; padding: 12px 24px; text-decoration: none; border-radius: 6px; font-weight: bold;">Verify Email</a>
                </p>
                <p style="font-size: 13px; color: #666;">If the button doesn't work, copy and paste this link into your browser:<br><a href="{verify_url}">{verify_url}</a></p>
                <hr style="border: none; border-top: 1px solid #eee; margin: 24px 0;">
                <p style="font-size: 12px; color: #999;">— The Kreektube Team</p>
            </div>
            """
            message = EmailMultiAlternatives(
                subject=subject,
                body=text_content,
                from_email=settings.DEFAULT_FROM_EMAIL,
                to=[email],
            )
            message.attach_alternative(html_content, "text/html")
            message.send(fail_silently=False)
        except Exception:
            # Never leak mailer internals to the caller; the account still works.
            import logging
            logging.getLogger(__name__).exception("Failed to send registration email to %s", email)
        return Response({"message": "If an account exists, a verification email has been sent"}, status=200)

User = get_user_model()


class JWTLoginView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def post(self, request):
        email = (request.data.get("email") or "").strip().lower()
        username = (request.data.get("username") or "").strip()
        password = request.data.get("password")
        if not email or not username or not password:
            return Response({"error": "All fields are required"}, status=400)
        try:
            user_obj = User.objects.get(email__iexact=email, username=username)
        except User.DoesNotExist:
            return Response({"error": "Email or username or password is incorrect"}, status=400)
        if not user_obj.is_active:
            return Response(
                {
                    "error": "account_soft_banned",
                    "detail": "Your account has been soft-banned by our moderators. To appeal, join our Discord server: https://discord.gg/3vCZw4UXKn",
                },
                status=403,
            )
        user = authenticate(username=user_obj.username, password=password)
        if user is None:
            return Response({"error": "Email or username or password is incorrect"}, status=400)
        MediaProfile.objects.get_or_create(user=user)
        refresh = RefreshToken.for_user(user)
        return Response({"refresh": str(refresh), "access": str(refresh.access_token)})


class JWTLogoutView(APIView):
    permission_classes = [IsAuthenticated]
    def post(self, request, *args, **kwargs):
        refresh_token = request.data.get("refresh")
        if not refresh_token:
            return Response({"error": "Refresh token is required"}, status=HTTP_400_BAD_REQUEST)
        try:
            token = RefreshToken(refresh_token)
            user = User.objects.filter(pk=token.payload.get("user_id")).first()
            token.blacklist()
            if user is not None:
                _blacklist_all_for_user(user)
            return Response({"message": "Logged out successfully"}, status=HTTP_205_RESET_CONTENT)
        except Exception as e:
            return Response({"error": "Invalid or expired refresh token"}, status=HTTP_400_BAD_REQUEST)


class UpdateProfileView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = (MultiPartParser, FormParser, JSONParser)

    def put(self, request):
        user = request.user
        profile, created = Profile.objects.get_or_create(user=user)
        response_data = {"success": "Profile updated successfully", "email_verification_sent": False, "avatar_url": None}

        # Validate every field before persisting anything, so a later error
        # (e.g. email verification failure) can't leave the account half-updated.
        new_username = (request.data.get("username") or "").strip()
        new_email = (request.data.get("email") or "").strip().lower()
        password = request.data.get("password")
        bio = request.data.get("bio")
        avatar = request.FILES.get("avatar")

        if new_username and new_username != user.username:
            if len(new_username) < 3:
                return Response({"error": "Username must be at least 3 characters"}, status=400)
            if len(new_username) > 30:
                return Response({"error": "Username must be 30 characters or fewer"}, status=400)
            if not re.match(r'^[a-zA-Z0-9_]+$', new_username):
                return Response({"error": "Username can only contain letters, numbers, and underscores"}, status=400)
            if User.objects.filter(username=new_username).exclude(pk=user.pk).exists():
                return Response({"error": "Username already taken"}, status=400)

        email_changed = bool(new_email) and new_email.lower() != (user.email or "").lower()
        if email_changed:
            if not _valid_email(new_email):
                return Response({"error": "Enter a valid email address"}, status=400)
            if User.objects.filter(email__iexact=new_email).exclude(pk=user.pk).exists():
                return Response({"error": "That email is already in use"}, status=400)
            if not password or not user.check_password(password):
                return Response({"error": "Password required to change email address"}, status=400)

        if bio is not None and len(bio) > 500:
            return Response({"error": "Bio must be 500 characters or fewer"}, status=400)

        if avatar is not None:
            max_avatar_bytes = 5 * 1024 * 1024
            if avatar.size > max_avatar_bytes:
                return Response({"error": "Avatar must be 5 MB or smaller"}, status=400)
            if not (avatar.content_type or "").startswith("image/"):
                return Response({"error": "Avatar must be an image file"}, status=400)

        with transaction.atomic():
            changed_fields = []
            if new_username and new_username != user.username:
                user.username = new_username
                changed_fields.append("username")
            if changed_fields:
                user.save(update_fields=changed_fields)

            if bio is not None:
                profile.bio = bio
            if avatar is not None:
                profile.avatar = avatar
            profile.save()

            if email_changed:
                token = default_token_generator.make_token(user)
                uid = urlsafe_base64_encode(force_bytes(user.pk))
                frontend_url = getattr(settings, "FRONTEND_URL", "").rstrip("/")
                link = (
                    f"{frontend_url}/verify-email?uid={uid}&token={quote(token, safe='')}"
                    f"&new_email={quote(new_email, safe='')}"
                )
                try:
                    send_mail(
                        subject="Verify Your New Email - Kreektube",
                        message=f"Click the link below to verify your new email:\n\n{link}",
                        from_email=settings.DEFAULT_FROM_EMAIL,
                        recipient_list=[new_email],
                        fail_silently=False,
                    )
                    response_data["email_verification_sent"] = True
                except Exception:
                    import logging
                    logging.getLogger(__name__).exception(
                        "Failed to send email-change verification to %s", new_email
                    )

        if profile.avatar:
            response_data["avatar_url"] = profile.avatar.url
        return Response(response_data, status=200)


class JWTResetPasswordView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "otp"

    def post(self, request, *args, **kwargs):
        email = request.data.get("email")
        if not email:
            return Response({"error": "Email is required"}, status=HTTP_400_BAD_REQUEST)
        user = User.objects.filter(email=email).first()
        if user is None:
            return Response({"detail": "Email Sent!"}, status=status.HTTP_200_OK)
        token = default_token_generator.make_token(user)
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        reset_link = f"{settings.FRONTEND_URL}/reset-password/{uid}/{token}/"
        send_mail(subject="Password Reset Request", message=f"Click the link to reset your password: {reset_link}", from_email=None, recipient_list=[email], fail_silently=False)
        return Response({"detail": "Email Sent!"}, status=status.HTTP_200_OK)


class CheckUserPLan(APIView):
    permission_classes = [IsAuthenticated]
    def get(self, request):
        user_plan, _ = Profile.objects.get_or_create(user=request.user)
        return Response({"message": user_plan.get_plan_display()})


class CheckUserInfo(APIView):
    permission_classes = [IsAuthenticated]
    def get(self, request):
        user_profile, _ = Profile.objects.get_or_create(user=request.user)
        media_profile, _ = MediaProfile.objects.get_or_create(user=request.user)
        media = MediaProfileSerializer(media_profile).data
        avatar = None
        if user_profile.avatar:
            avatar = user_profile.avatar.url
        return Response({
            "id": media_profile.pk,
            "username": request.user.username,
            "email": request.user.email,
            "plan": user_profile.get_plan_display(),
            "avatar": avatar
        })


# ---------------------------
# Cookie-based JWT Auth Views
# ---------------------------
class CookieTokenLoginView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"
    def post(self, request):
        username = request.data.get("username")
        password = request.data.get("password")
        if not username or not password:
            return Response({"error": "All fields are required"}, status=400)
        try:
            user_obj = User.objects.get(username=username)
        except User.DoesNotExist:
            return Response({"error": "Username or password is incorrect"}, status=400)
        if not user_obj.is_active:
            return Response(
                {
                    "error": "account_soft_banned",
                    "detail": "Your account has been soft-banned by our moderators. To appeal, join our Discord server: https://discord.gg/3vCZw4UXKn",
                },
                status=403,
            )
        user = authenticate(username=username, password=password)
        if user is None:
            return Response({"error": "Invalid credentials"}, status=400)
        MediaProfile.objects.get_or_create(user=user)
        refresh = RefreshToken.for_user(user)
        access_token = str(refresh.access_token)
        refresh_token = str(refresh)
        response = Response({"access": access_token, "refresh": refresh_token, "detail": "Login successful"})
        _set_auth_cookies(response, access_token, refresh_token)
        return response


class CookieTokenRefreshView(APIView):
    permission_classes = [AllowAny]
    def post(self, request):
        refresh_token = request.data.get("refresh") or request.COOKIES.get("refresh_token")
        if not refresh_token:
            return Response({"error": "Refresh token not found"}, status=401)
        try:
            refresh = RefreshToken(refresh_token)
            user = User.objects.filter(pk=refresh.payload.get("user_id"), is_active=True).first()
            if user is None:
                return Response({"error": "Account is deactivated"}, status=401)
            # Rotate: mint a brand-new refresh token, then blacklist the old one.
            # Re-using ``str(refresh)`` here would return a token that we are
            # about to blacklist (the JTI is unchanged), which silently broke
            # sessions after the access token expired.
            new_refresh_obj = RefreshToken.for_user(user)
            new_access = str(new_refresh_obj.access_token)
            new_refresh = str(new_refresh_obj)
            refresh.blacklist()
            response = Response({"access": new_access, "refresh": new_refresh, "detail": "Token refreshed"})
            _set_auth_cookies(response, new_access, new_refresh)
            return response
        except Exception:
            return Response({"error": "Invalid or expired refresh token"}, status=401)


class CookieTokenLogoutView(APIView):
    permission_classes = [AllowAny]
    def post(self, request):
        refresh_token = request.data.get("refresh") or request.COOKIES.get("refresh_token")
        user = None
        if refresh_token:
            try:
                token = RefreshToken(refresh_token)
                user = User.objects.filter(pk=token.payload.get("user_id")).first()
                token.blacklist()
            except Exception:
                pass
        if user is not None:
            _blacklist_all_for_user(user)
        response = Response({"detail": "Logged out successfully"}, status=205)
        _clear_auth_cookies(response)
        return response


class ResetPasswordView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "otp"

    def get(self, request):
        token = request.query_params.get("token")
        uidb64 = request.query_params.get("uid")
        if not token or not uidb64:
            return Response({"error": "Missing token or user ID"}, status=400)
        try:
            uid = force_str(urlsafe_base64_decode(uidb64))
            user = User.objects.get(pk=uid)
        except (TypeError, ValueError, OverflowError, User.DoesNotExist):
            return Response({"error": "Invalid or expired token"}, status=400)
        if default_token_generator.check_token(user, token):
            return Response({"token": token, "uid": uidb64}, status=200)
        else:
            return Response({"error": "Invalid or expired token"}, status=400)

    def post(self, request):
        email = (request.data.get("email") or "").strip().lower()
        if not email:
            return Response({"error": "Email is required"}, status=400)
        user = User.objects.filter(email__iexact=email, is_active=True).first()
        if user is None:
            # Do not reveal whether an account exists.
            return Response({"detail": "If an account exists, a reset link has been sent."}, status=200)

        token = default_token_generator.make_token(user)
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        reset_link = f"{settings.FRONTEND_URL}/reset-password/{uid}/{token}/"
        _send_forgot_password_email(user, reset_link)
        return Response({"detail": "If an account exists, a reset link has been sent."}, status=200)


class ConfirmResetPasswordView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "otp"

    def post(self, request):
        token = request.data.get("token")
        uidb64 = request.data.get("uid")
        new_password = request.data.get("new_password")
        if not token or not uidb64 or not new_password:
            return Response({"error": "Token, uid, and new password are required"}, status=400)
        password_error = _password_error(new_password)
        if password_error:
            return Response({"error": password_error}, status=400)
        try:
            uid = force_str(urlsafe_base64_decode(uidb64))
            user = User.objects.get(pk=uid)
        except (TypeError, ValueError, OverflowError, User.DoesNotExist):
            return Response({"error": "Invalid or expired reset link"}, status=400)
        if not default_token_generator.check_token(user, token):
            return Response({"error": "Invalid or expired reset link"}, status=400)
        user.set_password(new_password)
        user.save()
        return Response({"detail": "Password has been reset successfully"}, status=200)


# ---------------------------
# Recovery Email
# ---------------------------
class SetRecoveryEmail(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "otp"

    def post(self, request):
        recovery_email = (request.data.get("recovery_email") or "").strip().lower()
        if not recovery_email:
            return Response({"error": "Recovery email is required"}, status=400)
        if not _valid_email(recovery_email):
            return Response({"error": "Enter a valid email address"}, status=400)
        if recovery_email == (request.user.email or "").lower():
            return Response({"error": "Recovery email must be different from your account email"}, status=400)

        profile, _ = Profile.objects.get_or_create(user=request.user)
        profile.recovery_email = recovery_email
        profile.recovery_email_verified = False
        profile.save(update_fields=["recovery_email", "recovery_email_verified"])

        code = _create_security_code(request.user, "recovery_email")
        _send_code_email(request.user, code, "Verify Your Recovery Email - Kreektube", "recovery email verification", to_email=recovery_email)

        return Response({"detail": "Verification code sent to your recovery email"}, status=200)


class VerifyRecoveryEmail(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "otp"

    def post(self, request):
        code = request.data.get("code", "").strip()
        if not code:
            return Response({"error": "Verification code is required"}, status=400)

        ok, msg = _verify_security_code(request.user, code, "recovery_email")
        if not ok:
            return Response({"error": msg}, status=400)

        profile, _ = Profile.objects.get_or_create(user=request.user)
        profile.recovery_email_verified = True
        profile.save(update_fields=["recovery_email_verified"])

        return Response({"detail": "Recovery email verified successfully"}, status=200)


class ResendRecoveryEmailCode(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "otp"

    def post(self, request):
        profile, _ = Profile.objects.get_or_create(user=request.user)
        if not profile.recovery_email:
            return Response({"error": "No recovery email set"}, status=400)

        code = _create_security_code(request.user, "recovery_email")
        _send_code_email(request.user, code, "Verify Your Recovery Email - Kreektube", "recovery email verification", to_email=profile.recovery_email)

        return Response({"detail": "New verification code sent"}, status=200)


class GetRecoveryEmailInfo(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        profile, _ = Profile.objects.get_or_create(user=request.user)
        masked = _mask_email(profile.recovery_email) if profile.recovery_email else None
        return Response({
            "has_recovery_email": profile.recovery_email is not None,
            "recovery_email_verified": profile.recovery_email_verified,
            "masked_recovery_email": masked,
        }, status=200)


# ---------------------------
# Password Change (with email verification)
# ---------------------------
class RequestPasswordChange(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "otp"

    def post(self, request):
        current_password = request.data.get("current_password")
        new_password = request.data.get("new_password")

        if not current_password or not new_password:
            return Response({"error": "Current password and new password are required"}, status=400)
        if not request.user.check_password(current_password):
            return Response({"error": "Current password is incorrect"}, status=400)
        password_error = _password_error(new_password)
        if password_error:
            return Response({"error": password_error}, status=400)
        if current_password == new_password:
            return Response({"error": "New password must be different from current password"}, status=400)

        profile, _ = Profile.objects.get_or_create(user=request.user)
        if not profile.recovery_email or not profile.recovery_email_verified:
            return Response({
                "error": "You must set and verify a recovery email before changing your password",
                "needs_recovery_email": True,
            }, status=400)

        code = _create_security_code(request.user, "password_change")
        _send_code_email(request.user, code, "Verify Password Change - Kreektube", "password change")

        return Response({
            "detail": "Verification code sent to your recovery email",
            "masked_recovery_email": _mask_email(profile.recovery_email),
        }, status=200)


class ConfirmPasswordChange(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "otp"

    def post(self, request):
        code = request.data.get("code", "").strip()
        new_password = request.data.get("new_password")

        if not code or not new_password:
            return Response({"error": "Verification code and new password are required"}, status=400)
        password_error = _password_error(new_password)
        if password_error:
            return Response({"error": password_error}, status=400)

        ok, msg = _verify_security_code(request.user, code, "password_change")
        if not ok:
            return Response({"error": msg}, status=400)

        request.user.set_password(new_password)
        request.user.save()

        return Response({"detail": "Password changed successfully"}, status=200)


# ---------------------------
# Forgot Password (with recovery email verification)
# ---------------------------
class ForgotPasswordRequest(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "otp"

    def post(self, request):
        email = (request.data.get("email") or "").strip().lower()
        if not email:
            return Response({"error": "Email is required"}, status=400)

        user = User.objects.filter(email__iexact=email, is_active=True).first()
        if user is None:
            return Response({"detail": "If an account exists with this email, a recovery code has been sent."}, status=200)

        profile, _ = Profile.objects.get_or_create(user=user)
        if not profile.recovery_email or not profile.recovery_email_verified:
            token = default_token_generator.make_token(user)
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            reset_link = f"{settings.FRONTEND_URL}/reset-password/{uid}/{token}/"
            _send_forgot_password_email(user, reset_link)
            return Response({
                "detail": "If an account exists with this email, a reset link has been sent to your account email.",
                "method": "email_link",
                "has_recovery_email": False,
            }, status=200)

        code = _create_security_code(user, "password_reset")
        _send_code_email(user, code, "Reset Your Kreektube Password", "password reset")

        return Response({
            "detail": "If an account exists with this email, a recovery code has been sent.",
            "method": "verification_code",
            "has_recovery_email": True,
            "masked_recovery_email": _mask_email(profile.recovery_email),
        }, status=200)


class ForgotPasswordConfirm(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "otp"

    def post(self, request):
        email = (request.data.get("email") or "").strip().lower()
        code = (request.data.get("code") or "").strip()
        new_password = request.data.get("new_password", "")

        if not email or not code or not new_password:
            return Response({"error": "Email, code, and new password are required"}, status=400)
        password_error = _password_error(new_password)
        if password_error:
            return Response({"error": password_error}, status=400)

        user = User.objects.filter(email__iexact=email, is_active=True).first()
        if user is None:
            return Response({"error": "Invalid request"}, status=400)

        ok, msg = _verify_security_code(user, code, "password_reset")
        if not ok:
            return Response({"error": msg}, status=400)

        user.set_password(new_password)
        user.save()

        return Response({"detail": "Password has been reset successfully"}, status=200)


class ForgotPasswordResendCode(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "otp"

    def post(self, request):
        email = (request.data.get("email") or "").strip().lower()
        if not email:
            return Response({"error": "Email is required"}, status=400)

        user = User.objects.filter(email__iexact=email, is_active=True).first()
        if user is None:
            return Response({"detail": "If an account exists, a new code has been sent."}, status=200)

        profile, _ = Profile.objects.get_or_create(user=user)
        if not profile.recovery_email or not profile.recovery_email_verified:
            return Response({"error": "No verified recovery email found"}, status=400)

        code = _create_security_code(user, "password_reset")
        _send_code_email(user, code, "Reset Your Kreektube Password", "password reset")

        return Response({"detail": "New verification code sent"}, status=200)


def _send_forgot_password_email(user, reset_link):
    subject = "Reset Your Kreektube Password"
    text_content = (
        f"Hi,\n\nWe received a request to reset your Kreektube password. "
        f"Click the link below to choose a new one:\n\n{reset_link}\n\n"
        f"If you didn't request this, you can safely ignore this email.\n\n"
        f"This link will expire in 15 minutes.\n\n— The Kreektube Team"
    )
    html_content = f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px; margin: auto; padding: 24px; border: 1px solid #eee; border-radius: 8px;">
        <h2 style="color: #1a1a1a;">Kreektube</h2>
        <p>Hi,</p>
        <p>We received a request to reset your Kreektube password. Click the button below to choose a new one:</p>
        <p style="text-align: center; margin: 32px 0;">
            <a href="{reset_link}" style="background-color: #ff3d3d; color: #fff; padding: 12px 24px; text-decoration: none; border-radius: 6px; font-weight: bold;">Reset Password</a>
        </p>
        <p style="font-size: 13px; color: #666;">This link will expire in 15 minutes.</p>
        <hr style="border: none; border-top: 1px solid #eee; margin: 24px 0;">
        <p style="font-size: 12px; color: #999;">— The Kreektube Team</p>
    </div>
    """
    email_message = EmailMultiAlternatives(subject=subject, body=text_content, from_email=settings.DEFAULT_FROM_EMAIL, to=[user.email])
    email_message.attach_alternative(html_content, "text/html")
    try:
        email_message.send(fail_silently=False)
    except Exception as e:
        import logging
        logging.getLogger(__name__).error(f"Failed to send password reset email to {user.email}: {e}")
