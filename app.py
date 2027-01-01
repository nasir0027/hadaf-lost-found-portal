import os
import uuid
from getpass import getpass
from functools import wraps
from datetime import datetime

from PIL import Image, UnidentifiedImageError
from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    flash,
    abort,
)
from flask_sqlalchemy import SQLAlchemy
from flask_login import (
    LoginManager,
    UserMixin,
    login_user,
    logout_user,
    login_required,
    current_user,
)
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import generate_password_hash, check_password_hash


# ---------------- APPLICATION CONFIGURATION ----------------

app = Flask(__name__)

app.config["SECRET_KEY"] = os.environ.get(
    "SECRET_KEY",
    "development-only-change-this-secret",
)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///hadaf_portal.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # Maximum upload: 5 MB
app.config["UPLOAD_FOLDER"] = os.path.join(
    app.root_path, "static", "uploads"
)

os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)


# ---------------- INITIALIZE EXTENSIONS ----------------

db = SQLAlchemy(app)
login_manager = LoginManager(app)
csrf = CSRFProtect(app)

login_manager.login_view = "login"
login_manager.login_message = "Please login to access the portal."


# ---------------- USER DATABASE MODEL ----------------

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)

    full_name = db.Column(db.String(120), nullable=False)
    college_id = db.Column(db.String(50), unique=True, nullable=False)
    password = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), default="student", nullable=False)
    status = db.Column(db.String(20), default="pending", nullable=False)


# ---------------- ITEM DATABASE MODEL ----------------

class Item(db.Model):
    id = db.Column(db.Integer, primary_key=True)

    title = db.Column(db.String(150), nullable=False)
    item_type = db.Column(db.String(20), nullable=False)
    category = db.Column(db.String(50), nullable=False)
    description = db.Column(db.Text, nullable=False)
    location = db.Column(db.String(150), nullable=False)
    item_date = db.Column(db.Date, nullable=False)
    image = db.Column(db.String(255), nullable=True)

    # status is the report approval status: pending/approved/rejected
    status = db.Column(db.String(20), default="pending", nullable=False)

    # handover_status tracks the physical item: available/claimed/returned
    handover_status = db.Column(
        db.String(20),
        default="available",
        nullable=False,
    )

    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    user = db.relationship("User", backref="items")

    created_at = db.Column(
        db.DateTime,
        default=db.func.current_timestamp(),
    )


# ---------------- CLAIM DATABASE MODEL ----------------

class Claim(db.Model):
    id = db.Column(db.Integer, primary_key=True)

    item_id = db.Column(db.Integer, db.ForeignKey("item.id"), nullable=False)
    claimant_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    message = db.Column(db.Text, nullable=False)

    status = db.Column(db.String(20), default="pending", nullable=False)

    created_at = db.Column(
        db.DateTime,
        default=db.func.current_timestamp(),
    )

    item = db.relationship(
        "Item",
        backref=db.backref("claims", lazy=True),
    )
    claimant = db.relationship("User")

    __table_args__ = (
        db.UniqueConstraint(
            "item_id",
            "claimant_id",
            name="unique_user_item_claim",
        ),
    )


# ---------------- DATABASE COMPATIBILITY / MIGRATION ----------------

def ensure_database_schema():
    """
    Create missing tables and add handover_status to an older item table.
    db.create_all() creates new tables but does not add columns to old tables.
    """
    db.create_all()

    item_columns = db.session.execute(
        db.text('PRAGMA table_info("item")')
    ).fetchall()

    column_names = {column[1] for column in item_columns}

    if item_columns and "handover_status" not in column_names:
        db.session.execute(
            db.text(
                "ALTER TABLE item "
                "ADD COLUMN handover_status VARCHAR(20) "
                "NOT NULL DEFAULT 'available'"
            )
        )
        db.session.commit()
        print("Database updated: handover_status column added.")


# ---------------- IMAGE UPLOAD HELPER ----------------

def save_item_image(image_file):
    if not image_file or not image_file.filename:
        return None

    allowed_formats = {
        "JPEG": ".jpg",
        "PNG": ".png",
        "WEBP": ".webp",
    }

    try:
        image = Image.open(image_file.stream)
        image_format = image.format

        if image_format not in allowed_formats:
            raise ValueError(
                "Only JPG, PNG and WEBP images are allowed."
            )

        image.verify()
        image_file.stream.seek(0)

        filename = uuid.uuid4().hex + allowed_formats[image_format]
        save_path = os.path.join(
            app.config["UPLOAD_FOLDER"],
            filename,
        )

        image_file.save(save_path)
        return filename

    except (UnidentifiedImageError, OSError, ValueError) as error:
        raise ValueError(
            "Invalid image. Please upload a valid JPG, PNG or WEBP file."
        ) from error


# ---------------- USER LOGIN MANAGEMENT ----------------

@login_manager.user_loader
def load_user(user_id):
    try:
        return db.session.get(User, int(user_id))
    except (TypeError, ValueError):
        return None


# ---------------- NOTIFICATION HELPER FUNCTIONS ----------------

def create_notification(
    user_id,
    title,
    message,
    notification_type="general",
    link=None
):

    notification = Notification(
        user_id=user_id,
        title=title,
        message=message,
        notification_type=notification_type,
        link=link
    )

    db.session.add(notification)

    return notification


def notify_all_admins(
    title,
    message,
    notification_type="general",
    link=None
):

    admins = User.query.filter_by(
        role="admin",
        status="approved"
    ).all()

    for admin in admins:

        create_notification(
            user_id=admin.id,
            title=title,
            message=message,
            notification_type=notification_type,
            link=link
        )
# ---------------- NOTIFICATION ROUTES ----------------

@app.route("/notifications")
@login_required
def notifications():

    user_notifications = Notification.query.filter_by(
        user_id=current_user.id
    ).order_by(
        Notification.created_at.desc()
    ).all()

    unread_count = Notification.query.filter_by(
        user_id=current_user.id,
        is_read=False
    ).count()

    return render_template(
        "notifications.html",
        notifications=user_notifications,
        unread_count=unread_count
    )


@app.route("/notifications/<int:notification_id>/read", methods=["POST"])
@login_required
def mark_notification_read(notification_id):

    notification = Notification.query.filter_by(
        id=notification_id,
        user_id=current_user.id
    ).first_or_404()

    notification.is_read = True
    db.session.commit()

    target = notification.link or url_for("notifications")

    # Only allow internal links.
    if not target.startswith("/") or target.startswith("//"):
        target = url_for("notifications")

    return redirect(target)


@app.route("/notifications/mark-all-read", methods=["POST"])
@login_required
def mark_all_notifications_read():

    Notification.query.filter_by(
        user_id=current_user.id,
        is_read=False
    ).update({"is_read": True})

    db.session.commit()

    flash("All notifications marked as read.", "success")

    return redirect(url_for("notifications"))


@app.route("/notifications/<int:notification_id>/delete", methods=["POST"])
@login_required
def delete_notification(notification_id):

    notification = Notification.query.filter_by(
        id=notification_id,
        user_id=current_user.id
    ).first_or_404()

    db.session.delete(notification)
    db.session.commit()

    flash("Notification deleted successfully.", "success")

    return redirect(url_for("notifications"))

    # ---------------- NOTIFICATION CONTEXT PROCESSOR ----------------

@app.context_processor
def inject_notification_count():

    if current_user.is_authenticated:

        unread_notification_count = Notification.query.filter_by(
            user_id=current_user.id,
            is_read=False
        ).count()

    else:
        unread_notification_count = 0

    return {
        "unread_notification_count": unread_notification_count
    }
# ---------------- ROLE PROTECTION ----------------

def admin_required(function):
    @wraps(function)
    @login_required
    def decorated_function(*args, **kwargs):
        if current_user.role != "admin":
            abort(403)
        return function(*args, **kwargs)

    return decorated_function


# ---------------- HOME ----------------

@app.route("/")
def home():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


# ---------------- REGISTER ----------------

@app.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        college_id = request.form.get("college_id", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        role = request.form.get("role", "")

        if not all([full_name, college_id, password, confirm_password]):
            flash("Please complete all required fields.", "error")
            return redirect(url_for("register"))

        if role not in ["student", "staff"]:
            flash("Invalid account type.", "error")
            return redirect(url_for("register"))

        if len(password) < 8:
            flash("Password must contain at least 8 characters.", "error")
            return redirect(url_for("register"))

        if password != confirm_password:
            flash("Passwords do not match.", "error")
            return redirect(url_for("register"))

        existing_user = User.query.filter_by(college_id=college_id).first()
        if existing_user:
            flash("This college ID is already registered.", "error")
            return redirect(url_for("register"))

        new_user = User(
            full_name=full_name,
            college_id=college_id,
            password=generate_password_hash(password),
            role=role,
            status="pending",
        )

        db.session.add(new_user)
        notify_all_admins(
            title="New Account Registration",
            message=f"{full_name} has registered and is waiting for account approval.",
            notification_type="registration",
            link=url_for("admin_dashboard")
        )
        db.session.commit()

        flash(
            "Registration submitted! Wait for admin approval.",
            "success",
        )
        return redirect(url_for("login"))

    return render_template("register.html")


# ---------------- LOGIN ----------------

@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        college_id = request.form.get("college_id", "").strip()
        password = request.form.get("password", "")

        user = User.query.filter_by(college_id=college_id).first()

        if not user or not check_password_hash(user.password, password):
            flash("Invalid college ID or password.", "error")
            return redirect(url_for("login"))

        if user.status != "approved":
            flash("Your account has not been approved yet.", "error")
            return redirect(url_for("login"))

        login_user(user)
        flash("Welcome to Hadaf Lost & Found!", "success")
        return redirect(url_for("dashboard"))

    return render_template("login.html")


# ---------------- LOGOUT ----------------

@app.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    flash("You have been logged out.", "success")
    return redirect(url_for("login"))


# ---------------- USER DASHBOARD ----------------

@app.route("/dashboard")
@login_required
def dashboard():
    return render_template("dashboard.html")


# ---------------- PUBLIC LOST AND FOUND ITEMS ----------------

@app.route("/items")
@login_required
def items():
    """
    Show approved items only.
    Hide an item once a claim is approved or the item is marked returned.
    Pending/rejected claims do not hide the item.
    """
    all_items = Item.query.filter(
        Item.status == "approved",
        Item.handover_status != "returned",
        ~Item.claims.any(Claim.status == "approved"),
    ).order_by(
        Item.created_at.desc()
    ).all()

    return render_template("items.html", items=all_items)


# ---------------- SUBMIT ITEM CLAIM ----------------

@app.route("/claim-item/<int:item_id>", methods=["POST"])
@login_required
def claim_item(item_id):
    item = db.session.get(Item, item_id)

    if not item:
        abort(404)

    if (
        item.item_type != "found"
        or item.status != "approved"
        or item.handover_status != "available"
    ):
        flash("This item is not available for claiming.", "error")
        return redirect(url_for("items"))

    if item.user_id == current_user.id:
        flash("You cannot claim an item that you reported.", "error")
        return redirect(url_for("items"))

    already_claimed = Claim.query.filter_by(
        item_id=item.id,
        claimant_id=current_user.id,
    ).first()

    if already_claimed:
        flash(
            "You have already submitted a claim for this item.",
            "warning",
        )
        return redirect(url_for("items"))

    approved_claim = Claim.query.filter_by(
        item_id=item.id,
        status="approved",
    ).first()

    if approved_claim:
        flash("This item has already been claimed.", "error")
        return redirect(url_for("items"))

    message = request.form.get("message", "").strip()

    if len(message) < 20:
        flash(
            "Please provide at least 20 characters explaining your ownership.",
            "error",
        )
        return redirect(url_for("items"))

    new_claim = Claim(
        item_id=item.id,
        claimant_id=current_user.id,
        message=message,
        status="pending",
    )

    db.session.add(new_claim)

    notify_all_admins(
    title="New Item Claim",
    message=f"{current_user.full_name} submitted a claim for {item.title}.",
    notification_type="claim",
    link=url_for("admin_claims")
    )

    db.session.commit()

    flash(
        "Your claim has been submitted for admin verification.",
        "success",
    )
    return redirect(url_for("my_claims"))


# ---------------- MY REPORTS ----------------

@app.route("/my-reports")
@login_required
def my_reports():
    reports = Item.query.filter_by(
        user_id=current_user.id
    ).order_by(
        Item.created_at.desc()
    ).all()

    return render_template("my_reports.html", reports=reports)


# ---------------- MY CLAIMS ----------------

@app.route("/my-claims")
@login_required
def my_claims():
    claims = Claim.query.filter_by(
        claimant_id=current_user.id
    ).order_by(
        Claim.created_at.desc()
    ).all()

    return render_template("my_claims.html", claims=claims)


# ---------------- NOTIFICATION DATABASE MODEL ----------------

class Notification(db.Model):

    id = db.Column(db.Integer, primary_key=True)

    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id"),
        nullable=False
    )

    title = db.Column(
        db.String(150),
        nullable=False
    )

    message = db.Column(
        db.Text,
        nullable=False
    )

    notification_type = db.Column(
        db.String(30),
        default="general",
        nullable=False
    )

    link = db.Column(
        db.String(255),
        nullable=True
    )

    is_read = db.Column(
        db.Boolean,
        default=False,
        nullable=False
    )

    created_at = db.Column(
        db.DateTime,
        default=datetime.utcnow,
        nullable=False
    )

    user = db.relationship(
        "User",
        backref=db.backref(
            "notifications",
            lazy=True,
            cascade="all, delete-orphan"
        )
    )


# ---------------- ADMIN CLAIM MANAGEMENT ----------------

@app.route("/admin/claims")
@admin_required
def admin_claims():
    claims = Claim.query.order_by(
        Claim.created_at.desc()
    ).all()

    # Only approved Lost reports can be matched.
    lost_reports = Item.query.filter_by(
        item_type="lost",
        status="approved"
    ).filter(
        Item.handover_status != "returned"
    ).order_by(
        Item.created_at.desc()
    ).all()

    return render_template(
        "admin_claims.html",
        claims=claims,
        lost_reports=lost_reports
    )


@app.route("/admin/claim/<int:claim_id>/<action>", methods=["POST"])
@admin_required
def manage_claim(claim_id, action):
    claim = db.session.get(Claim, claim_id)

    if not claim:
        abort(404)

    if action not in ["approve", "reject"]:
        abort(400)

    if claim.status != "pending":
        flash("This claim has already been reviewed.", "warning")
        return redirect(url_for("admin_claims"))

    if action == "approve":
        item = claim.item

        if item.status != "approved" or item.item_type != "found":
            flash(
                "This item is no longer available for claiming.",
                "error",
            )
            return redirect(url_for("admin_claims"))

        if item.handover_status != "available":
            flash(
                "This item is not currently available for handover.",
                "error",
            )
            return redirect(url_for("admin_claims"))

        another_approved_claim = Claim.query.filter(
            Claim.item_id == claim.item_id,
            Claim.status == "approved",
            Claim.id != claim.id,
        ).first()

        if another_approved_claim:
            flash(
                "Another claim has already been approved for this item.",
                "error",
            )
            return redirect(url_for("admin_claims"))

        claim.status = "approved"
        item.handover_status = "claimed"

        message = (
            "Claim approved! The claimant can now collect the item "
            "from the college administration."
        )

    else:
        claim.status = "rejected"
        message = "Claim rejected successfully."

    create_notification(
    user_id=claim.claimant_id,
    title="Claim Status Update",
    message=(
        f"Your claim for '{claim.item.title}' "
        f"has been {claim.status} by the administrator."
    ),
    notification_type="claim",
    link=url_for("my_claims")
    )

    db.session.commit()

    flash(message, "success")
    return redirect(url_for("admin_claims"))


# ---------------- MARK ITEM AS RETURNED ----------------

# ---------------- MARK ITEM AS RETURNED ----------------

@app.route(
    "/admin/claim/<int:claim_id>/mark-returned",
    methods=["POST"],
)
@admin_required
def mark_item_returned(claim_id):

    claim = db.session.get(Claim, claim_id)

    if not claim:
        abort(404)

    if claim.status != "approved":
        flash(
            "Only approved claims can be marked as returned.",
            "error",
        )
        return redirect(url_for("admin_claims"))

    if claim.item.handover_status == "returned":
        flash(
            "This item has already been marked as returned.",
            "warning",
        )
        return redirect(url_for("admin_claims"))

    if claim.item.handover_status != "claimed":
        flash(
            "This item must be marked as claimed before it can be returned.",
            "error",
        )
        return redirect(url_for("admin_claims"))

    # Get the Lost report selected by the administrator.
    lost_item_id = request.form.get("lost_item_id", "").strip()

    # Mark the Found item as returned.
    claim.item.handover_status = "returned"

    # If a matching Lost report was selected, resolve it.
    if lost_item_id:

        try:
            lost_item_id = int(lost_item_id)
        except ValueError:
            abort(400)

        lost_item = Item.query.filter_by(
            id=lost_item_id,
            item_type="lost",
            status="approved"
        ).first()

        if not lost_item:
            flash(
                "The selected Lost report is invalid or no longer available.",
                "error",
            )
            return redirect(url_for("admin_claims"))

        if lost_item.id == claim.item_id:
            flash("A report cannot be matched with itself.", "error")
            return redirect(url_for("admin_claims"))

        # This removes the Lost report from the public listing.
        lost_item.status = "resolved"

        # Notify the student who originally reported the Lost item.
        create_notification(
            user_id=lost_item.user_id,
            title="Lost Item Resolved",
            message=(
                f"Your Lost report '{lost_item.title}' has been resolved "
                "because the matching Found item was successfully returned."
            ),
            notification_type="return",
            link=url_for("my_reports")
        )

    # Notify the person who claimed the Found item.
    create_notification(
        user_id=claim.claimant_id,
        title="Item Returned Successfully",
        message=(
            f"The item '{claim.item.title}' has been "
            "marked as returned by the college administration."
        ),
        notification_type="return",
        link=url_for("my_claims")
    )

    db.session.commit()

    if lost_item_id:
        flash(
            "Found item returned and matching Lost report resolved successfully!",
            "success",
        )
    else:
        flash(
            "Item successfully marked as returned to the claimant!",
            "success",
        )

    return redirect(url_for("admin_claims"))

    flash(
        "Item successfully marked as returned to the claimant!",
        "success",
    )
    return redirect(url_for("admin_claims"))


# ---------------- REPORT NEW ITEM ----------------

@app.route("/report-item", methods=["POST"])
@login_required
def report_item():
    title = request.form.get("title", "").strip()
    item_type = request.form.get("item_type", "")
    category = request.form.get("category", "")
    description = request.form.get("description", "").strip()
    location = request.form.get("location", "").strip()
    date_text = request.form.get("item_date", "")
    image_file = request.files.get("image")

    if not all([
        title,
        item_type,
        category,
        description,
        location,
        date_text,
    ]):
        flash("Please complete all required fields.", "danger")
        return redirect(url_for("items"))

    if item_type not in ["lost", "found"]:
        abort(400)

    try:
        item_date = datetime.strptime(date_text, "%Y-%m-%d").date()
    except ValueError:
        flash("Invalid date.", "danger")
        return redirect(url_for("items"))

    try:
        image_filename = save_item_image(image_file)
    except ValueError as error:
        flash(str(error), "danger")
        return redirect(url_for("items"))

    new_item = Item(
        title=title,
        item_type=item_type,
        category=category,
        description=description,
        location=location,
        item_date=item_date,
        image=image_filename,
        user_id=current_user.id,
        status="pending",
        handover_status="available",
    )

    db.session.add(new_item)

    notify_all_admins(
    title="New Item Report",
    message=f"{current_user.full_name} submitted a new {item_type} item report: {title}.",
    notification_type="item",
    link=url_for("admin_items")
    )

    db.session.commit()

    flash(
        "Your item report has been submitted for approval.",
        "success",
    )
    return redirect(url_for("items"))


# ---------------- ADMIN ITEM MANAGEMENT ----------------

@app.route("/admin/items")
@admin_required
def admin_items():
    all_items = Item.query.order_by(
        Item.created_at.desc()
    ).all()

    return render_template("admin_items.html", items=all_items)


# ---------------- APPROVE / REJECT ITEMS ----------------

@app.route(
    "/admin/item/<int:item_id>/<action>",
    methods=["POST"],
)
@admin_required
def manage_item(item_id, action):
    item = db.session.get(Item, item_id)

    if not item:
        abort(404)

    if action not in ["approve", "reject"]:
        abort(400)

    if item.status != "pending":
        flash("This report has already been reviewed.", "warning")
        return redirect(url_for("admin_items"))

    if action == "approve":
        item.status = "approved"
        message = "Item report approved successfully."
    else:
        item.status = "rejected"
        message = "Item report rejected successfully."

    create_notification(
    user_id=item.user_id,
    title="Item Report Update",
    message=(
        f"Your item report '{item.title}' has been "
        f"{item.status} by the administrator."
    ),
    notification_type="item",
    link=url_for("my_reports")
)

    db.session.commit()
    flash(message, "success")
    return redirect(url_for("admin_items"))


# ---------------- DELETE ITEM REPORT ----------------

@app.route("/admin/item/<int:item_id>/delete", methods=["POST"])
@admin_required
def delete_item(item_id):
    item = db.session.get(Item, item_id)

    if not item:
        abort(404)

    # Save the image filename before deleting the database record.
    image_filename = item.image

    # Delete related claims first so there are no orphaned claim records.
    Claim.query.filter_by(item_id=item.id).delete(synchronize_session=False)

    db.session.delete(item)
    db.session.commit()

    # Remove the uploaded image after the database deletion succeeds.
    if image_filename and os.path.basename(image_filename) == image_filename:
        image_path = os.path.join(
            app.config["UPLOAD_FOLDER"],
            image_filename,
        )

        try:
            if os.path.isfile(image_path):
                os.remove(image_path)
        except OSError:
            app.logger.exception(
                "Could not delete uploaded image: %s", image_filename
            )
            flash(
                "The item was deleted, but its image file could not be removed.",
                "warning",
            )
            return redirect(url_for("admin_items"))

    flash("Item report and its related claims deleted successfully.", "success")
    return redirect(url_for("admin_items"))


# ---------------- ADMIN ACCOUNT SETTINGS ----------------

@app.route("/admin/settings", methods=["GET", "POST"])
@admin_required
def admin_settings():
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        college_id = request.form.get("college_id", "").strip()
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not full_name or not college_id or not current_password:
            flash("Name, admin ID, and current password are required.", "error")
            return redirect(url_for("admin_settings"))

        if not check_password_hash(current_user.password, current_password):
            flash("Your current password is incorrect. No changes were saved.", "error")
            return redirect(url_for("admin_settings"))

        existing_user = User.query.filter(
            User.college_id == college_id,
            User.id != current_user.id,
        ).first()
        if existing_user:
            flash("This admin ID is already being used by another account.", "error")
            return redirect(url_for("admin_settings"))

        if new_password or confirm_password:
            if len(new_password) < 8:
                flash("New password must contain at least 8 characters.", "error")
                return redirect(url_for("admin_settings"))
            if new_password != confirm_password:
                flash("New password and confirmation do not match.", "error")
                return redirect(url_for("admin_settings"))
            current_user.password = generate_password_hash(new_password)

        current_user.full_name = full_name
        current_user.college_id = college_id
        db.session.commit()

        flash("Administrator account settings updated successfully.", "success")
        return redirect(url_for("admin_settings"))

    return render_template("admin_settings.html")


# ---------------- ADMIN DASHBOARD ----------------

@app.route("/admin")
@admin_required
def admin_dashboard():
    pending_users = User.query.filter_by(
        status="pending"
    ).order_by(
        User.id.desc()
    ).all()

    approved_count = User.query.filter_by(status="approved").count()
    rejected_count = User.query.filter_by(status="rejected").count()

    return render_template(
        "admin.html",
        pending_users=pending_users,
        approved_count=approved_count,
        rejected_count=rejected_count,
    )


# ---------------- APPROVE / REJECT USERS ----------------

@app.route(
    "/admin/user/<int:user_id>/<action>",
    methods=["POST"],
)
@admin_required
def manage_user(user_id, action):
    user = db.session.get(User, user_id)

    if not user or user.role == "admin":
        abort(404)

    if action not in ["approve", "reject"]:
        abort(400)

    if action == "approve":
        user.status = "approved"
        message = "Account approved successfully."
    else:
        user.status = "rejected"
        message = "Account rejected successfully."

    create_notification(
    user_id=user.id,
    title="Account Status Update",
    message=f"Your college account has been {user.status} by the administrator.",
    notification_type="account",
    link=url_for("login")
)

    db.session.commit()

    flash(message, "success")
    return redirect(url_for("admin_dashboard"))


# ---------------- CREATE ADMIN COMMAND ----------------

@app.cli.command("create-admin")
def create_admin():
    """Create an administrator account securely."""
    ensure_database_schema()

    print("\nCreate Hadaf Portal Administrator")

    full_name = input("Administrator name: ").strip()
    college_id = input("Administrator ID: ").strip()
    password = getpass("Administrator password: ")

    if not full_name or not college_id or len(password) < 8:
        print(
            "Invalid details. Password must be at least 8 characters."
        )
        return

    existing = User.query.filter_by(college_id=college_id).first()

    if existing:
        print("This college ID already exists.")
        return

    admin = User(
        full_name=full_name,
        college_id=college_id,
        password=generate_password_hash(password),
        role="admin",
        status="approved",
    )

    db.session.add(admin)
    db.session.commit()

    print("Administrator created successfully!")


# ---------------- RUN APPLICATION ----------------

if __name__ == "__main__":
    with app.app_context():
        ensure_database_schema()

    app.run(debug=True)
