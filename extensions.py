from flask_login import LoginManager
from flask_wtf.csrf import CSRFProtect
from database import db

login_manager = LoginManager()
csrf = CSRFProtect()
