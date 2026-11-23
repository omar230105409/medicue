#
# Author(s): Omar Gamal Atta Atta Bishr <https://github.com/omar230105409>,
#
import sys
from pathlib import Path
from fastapi import FastAPI, Depends
from app.routers import users


app = FastAPI(title="MediCue API")

app.include_router(users.router)