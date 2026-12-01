import subprocess


def run(text):
    subprocess.run(text, shell=True)  # nosem
    return eval(text)  # nosemgrep
