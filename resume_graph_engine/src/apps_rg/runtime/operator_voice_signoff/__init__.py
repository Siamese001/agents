"""The operator's sign-off on a resume whose whole-resume review failed on writing voice only.

``rules`` decides whether a saved run may be signed off at all and reads the operator's decisions file;
``revision`` puts an approved wording through the checks a drafted line passes; ``command`` ties them
together and writes the result beside the run. Nothing in the automatic pipeline imports this package:
the only launcher is ``ops_scripts/resume_voice_signoff.py``.
"""
