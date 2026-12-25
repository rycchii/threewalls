# Try threewalls

Thanks for helping. You'll have AI agents build one small feature in a practice project, then answer a few
questions about how it went. **The confusing parts are the most useful thing you can report,** so please don't
work around a problem without writing it down.

**Time:** about 20 minutes, mostly reading. **Cost:** each run uses your own Claude plan or API credit. The same
practice run cost its author $0.46 on a Mac and $0.40 on Linux. The setup below stops a run from starting another
agent after $2.

## Before you start

You need a Mac or a computer with Ubuntu Linux, Git, [Claude Code](https://code.claude.com/docs) (signed in), and
Python 3.12 or newer. Windows isn't supported yet. Check them:

```bash
git --version
claude --version
python3 --version
```

If Python is older than 3.12 on a Mac, install a newer one from [python.org](https://www.python.org/downloads/) and
open a new terminal window. On Linux, Ubuntu 24.04 already has a new enough one, and Ubuntu 22.04 doesn't.

**On Linux only,** also install the tool that keeps AI-written tests away from your files, and Python's virtual
environments:

```bash
sudo apt update
sudo apt install bubblewrap python3-venv
```

On Ubuntu 24.04, bubblewrap is blocked until you add Ubuntu's own security profile for it. You do this once:

```bash
sudo apt install apparmor-profiles
sudo cp /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/
sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
```

**No Linux computer?** A [GitHub codespace](https://github.com/codespaces) works too. It didn't need the security
profile when we tried it. Use this line in place of `python3 -m venv venv` in step 1:

```bash
"$(readlink -f "$(command -v python3)")" -m venv venv
```

**What to know first:**

- This is an early student research project. It reduces risk but doesn't remove it: see
  [what it does not stop](README.md#what-it-does-not-stop).
- Your request and the project's files are sent to Claude through your own account.
- For this test, use the practice project below, not work code or anything private.

## 1. Set up

Everything goes in one new folder, `threewalls-test`, in your home folder. Paste this:

```bash
mkdir ~/threewalls-test && cd ~/threewalls-test
python3 -m venv venv
source venv/bin/activate
python3 -m pip install pytest git+https://github.com/rycchii/threewalls@v0.14.0
threewalls --version
```

The last line should print `threewalls 0.14.0`. If you open a new terminal window later, run
`cd ~/threewalls-test/practice && source ../venv/bin/activate` first.

Now make the practice project:

```bash
mkdir practice && cd practice
git init
mkdir src tests
printf 'def shout(text: str) -> str:\n    """Return text in capitals."""\n    return text.upper()\n' > src/textkit.py
printf 'from textkit import shout\n\n\ndef test_shout():\n    assert shout("hi") == "HI"\n' > tests/test_textkit.py
printf 'max_cost_usd = 2.0\n' > .threewalls.toml
git add .
git commit -m "Practice project"
```

If Git asks who you are, run the two `git config` commands it shows, then the last line again.

## 2. Run it

**Plan.** An AI writes a plan. It can't change anything.

```bash
threewalls plan "Add a function that counts how often each word appears in a text, ignoring case and punctuation"
```

**Approve.** Read the plan it shows. If you're happy with it, type `approve`.

```bash
threewalls approve
```

**Build.** One AI writes the code, another writes tests, the tests run, and a third AI reviews the result. This
takes a few minutes.

```bash
threewalls build
```

**Merge.** Read the summary. To see the code first, run the `git diff` command that `build` printed. If you're happy
with it, type `merge`.

```bash
threewalls merge
```

**Look back.** This makes a web page showing who did what:

```bash
threewalls show
```

If it stops at any point, copy the message that starts with `STOPPED` into your feedback. That counts as a useful
result, so you don't have to fix it.

## 3. Tell us how it went

Short answers are fine. Copy these and send them to whoever invited you, or
[open an issue](https://github.com/rycchii/threewalls/issues/new). Issues are public, so leave out anything private.

```
1. How far did you get? (setup / plan / approve / build / merge / show)
2. Where did you first get stuck or confused, and what did the screen say?
3. In your own words, what does threewalls do?
4. When you approved the plan, did you read it? What were you checking for?
5. When you merged, did you feel you knew what you were agreeing to? What was missing?
6. Did any message make you trust the result more, or less? Which one?
7. Roughly how long did it take, and what did it cost? (see: threewalls status)
8. Would you use this on a real project? Why, or why not?
9. What one thing would you change?

Versions (from: threewalls --version, python3 --version, claude --version, and
sw_vers -productVersion on a Mac or grep PRETTY_NAME /etc/os-release on Linux):
```

## 4. Clean up

When you're done, you can delete the `threewalls-test` folder from your home folder. threewalls also keeps a signing
key in a hidden folder, `~/.threewalls`, which you can delete too if you won't use it again. If you used a codespace,
delete the codespace instead: that also removes the Claude sign-in saved in it.
