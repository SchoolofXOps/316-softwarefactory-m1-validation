import subprocess


def run(cmd, text):
    subprocess.run(cmd, shell=True)
    return eval(text)
