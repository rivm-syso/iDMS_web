#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Created on Tue Nov 12 14:33:10 2019

@author: wierinve
"""
import functools
import logging
import time
from datetime import timedelta

from flask import Blueprint, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_user, logout_user
from idms.common.irods.user import UserAuthFailure

from idms.web.app.utils.appconfig import get_flask_config
from idms.web.app.utils.webuser import WebUser

from .. import messages

bp = Blueprint('auth', __name__, url_prefix='/auth')

@bp.route("/login", methods=('GET', 'POST'))
def login():
    if request.method == 'POST':
        requestdata = request.form.to_dict()
        # env = current_app.config["IRODS_ENVS"][requestdata['environment']]
        env_entry = get_flask_config()['IRODS_ENVS'][requestdata['environment']]
        logging.info(f"ENVIRONMENT: {env_entry}")
        try:
            user = WebUser.login(username=requestdata['username'],
                    password=requestdata['password'],
                    irods_config=env_entry["irods_config"],
                    # \/ get passed onto WebUser creation
                    web_env=env_entry["web_config"],
                    env_tag=requestdata['environment'],
                    )
        except UserAuthFailure:
            logging.info(f"User {requestdata['username']} failed to log in to {requestdata['environment']} ({env_entry})")
            flash('Login to the web interface failed', 'login')
            return redirect(url_for("auth.login"))
        logging.info(f"User {user} logged in to {requestdata['environment']}")
        login_user(user, duration=timedelta(hours=24))
        user.store()
        user.settings['last_login'] = int(time.time())

        # Check for messages
        for message in messages.get_my_login_messages():
            flash(message, "news")
        return redirect(requestdata['next'])
    else:
        nexturl = request.args.get('next', default='/', type=str)
        return render_template('login.html', next=nexturl, envs=current_app.config["IRODS_ENVS"])


@bp.route('/logout')
def logout():
    if isinstance(current_user, WebUser):
        logging.info(f"User {current_user.username} logged out of {current_user.env_tag} environment")
        current_user.delete()
    # TODO Remie: remove iRODS sessions as well?
    logout_user()
    return redirect(url_for('auth.login'))

# This decorator can be used for API functions that require authentication
def auth_endpoint(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated:
            return jsonify({'msg': 'Authentication required'}), 401
        return func(*args, **kwargs)
    return wrapper
