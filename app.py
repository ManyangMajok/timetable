from flask import Flask, render_template, request, redirect, url_for
from flask_sqlalchemy import SQLAlchemy
from datetime import date, timedelta, datetime
import calendar
import os
import random

app = Flask(__name__)

basedir = os.path.abspath(os.path.dirname(__file__))
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///' + os.path.join(basedir, 'schedule.db')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
db = SQLAlchemy(app)

class ScheduleOverride(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.String(10), unique=True, nullable=False)
    off_person = db.Column(db.String(50), nullable=False)
    reason = db.Column(db.String(50), nullable=True) # 'Manual', 'Sick', 'Reshuffled'

PEOPLE = ["Manyang", "Doreen", "Victoria", "Paul"]

def get_base_schedule(target_date):
    """The algorithmic rules, now starting with Doreen."""
    weekday = target_date.weekday()
    
    if weekday > 4: return "Weekend", []
    if weekday == 0: return "None", PEOPLE

    week_cycle = target_date.isocalendar()[1] % 4 
    
    # 1=Tue, 2=Wed, 3=Thu, 4=Fri
    # Shifted to start with Doreen, preserving Manyang's Wed/Fri rule and 1 Friday each
    schedule_map = {
        0: {1: "Doreen", 2: "Manyang", 3: "Victoria", 4: "Paul"},
        1: {1: "Victoria", 2: "Manyang", 3: "Paul", 4: "Doreen"},
        2: {1: "Paul", 2: "Manyang", 3: "Doreen", 4: "Victoria"},
        3: {1: "Victoria", 2: "Paul", 3: "Doreen", 4: "Manyang"}, 
    }

    off_person = schedule_map[week_cycle][weekday]
    working_people = [p for p in PEOPLE if p != off_person]
    return off_person, working_people

def get_effective_off_person(target_date):
    """Checks DB for override, otherwise returns base schedule."""
    date_str = target_date.strftime("%Y-%m-%d")
    override = ScheduleOverride.query.filter_by(date=date_str).first()
    if override:
        return override.off_person
    return get_base_schedule(target_date)[0]

def set_override(date_obj, off_person, reason="Manual"):
    """Helper to save or update an override."""
    date_str = date_obj.strftime("%Y-%m-%d")
    existing = ScheduleOverride.query.filter_by(date=date_str).first()
    if existing:
        existing.off_person = off_person
        existing.reason = reason
    else:
        new_ovr = ScheduleOverride(date=date_str, off_person=off_person, reason=reason)
        db.session.add(new_ovr)
    db.session.commit()

def generate_date_range(start_date, end_date):
    schedule_data = []
    current_date = start_date
    overrides = ScheduleOverride.query.filter(
        ScheduleOverride.date >= start_date.strftime("%Y-%m-%d"),
        ScheduleOverride.date <= end_date.strftime("%Y-%m-%d")
    ).all()
    override_dict = {o.date: o for o in overrides}

    while current_date <= end_date:
        if current_date.weekday() <= 4:
            date_str = current_date.strftime("%Y-%m-%d")
            day_name = current_date.strftime("%A")
            
            if date_str in override_dict:
                ovr = override_dict[date_str]
                off_person = ovr.off_person
                reason = ovr.reason
                working = [] if off_person == "Public Holiday" else [p for p in PEOPLE if p != off_person]
                is_modified = True
            else:
                off_person, working = get_base_schedule(current_date)
                reason = ""
                is_modified = False

            schedule_data.append({
                "date": date_str, "day_name": day_name,
                "off_person": off_person,
                "working": ", ".join(working) if working else "Office Closed",
                "is_modified": is_modified, "reason": reason
            })
        current_date += timedelta(days=1)
    return schedule_data

@app.route("/")
def index():
    filter_type = request.args.get("filter", "this_week")
    today = date.today()
    
    if filter_type == "this_week":
        start_date = today - timedelta(days=today.weekday())
        end_date = start_date + timedelta(days=4)
    elif filter_type == "this_month":
        start_date = today.replace(day=1)
        _, last_day = calendar.monthrange(today.year, today.month)
        end_date = today.replace(day=last_day)
    elif filter_type == "next_month":
        next_month = today.month + 1 if today.month < 12 else 1
        next_year = today.year if today.month < 12 else today.year + 1
        start_date = date(next_year, next_month, 1)
        _, last_day = calendar.monthrange(next_year, next_month)
        end_date = date(next_year, next_month, last_day)

    schedule = generate_date_range(start_date, end_date)
    return render_template("index.html", schedule=schedule, filter_type=filter_type)

@app.route("/sick_swap", methods=["POST"])
def sick_swap():
    """Marks a person sick and swaps their official off day with the person covering them."""
    sick_person = request.form.get("sick_person")
    sick_date_str = request.form.get("sick_date")
    sick_date = datetime.strptime(sick_date_str, "%Y-%m-%d").date()
    
    # Ignore weekends and Mondays for off-day swaps
    if sick_date.weekday() == 0 or sick_date.weekday() > 4:
        return redirect(request.referrer or url_for("index"))

    # 1. Who was originally supposed to be off on the sick day?
    originally_off = get_effective_off_person(sick_date)

    # 2. Find when the sick person was scheduled to be off this week
    start_of_week = sick_date - timedelta(days=sick_date.weekday())
    sick_persons_official_off_date = None
    
    for i in range(1, 5): # Check Tue-Fri
        check_date = start_of_week + timedelta(days=i)
        if get_effective_off_person(check_date) == sick_person:
            sick_persons_official_off_date = check_date
            break

    # 3. Apply the overrides
    set_override(sick_date, sick_person, reason="Sick")
    
    if sick_persons_official_off_date and originally_off != sick_person:
        # Give the person who covered the shift the sick person's original day off
        set_override(sick_persons_official_off_date, originally_off, reason="Swapped (Covered Sick Day)")

    return redirect(request.referrer or url_for("index"))

@app.route("/reshuffle_week", methods=["POST"])
def reshuffle_week():
    """Randomly reassigns Tue, Wed, Thu, Fri for a given week."""
    target_date_str = request.form.get("week_date")
    target_date = datetime.strptime(target_date_str, "%Y-%m-%d").date()
    
    start_of_week = target_date - timedelta(days=target_date.weekday())
    days_to_assign = [start_of_week + timedelta(days=i) for i in range(1, 5)] # Tue-Fri
    
    shuffled_people = PEOPLE.copy()
    random.shuffle(shuffled_people)
    
    for i, day in enumerate(days_to_assign):
        set_override(day, shuffled_people[i], reason="Reshuffled")
        
    return redirect(request.referrer or url_for("index"))

@app.route("/delete_override/<date_str>")
def delete_override(date_str):
    override = ScheduleOverride.query.filter_by(date=date_str).first()
    if override:
        db.session.delete(override)
        db.session.commit()
    return redirect(request.referrer or url_for("index"))

if __name__ == "__main__":
    app.run(debug=True)