"""run-macro-container: run the macro btn_run_macro in an .xlsm file, with LibreOffice.

To try a file on your own computer first, without AWS (needs Docker Desktop):
  docker build -t run-macro jobs/run_macro
  docker run --rm -v "${PWD}:/files" --entrypoint python3 run-macro run_macro.py /files/my.xlsm /files/results
"""

import filecmp
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, is_zipfile

import boto3
import uno
from com.sun.star.beans import PropertyValue
from com.sun.star.connection import NoConnectException
from com.sun.star.lang import DisposedException, IllegalArgumentException
from com.sun.star.script.provider import ScriptFrameworkErrorException
from com.sun.star.uno import Exception as LibreOfficeError

s3 = boto3.client("s3")

MACRO = "btn_run_macro"
LIMIT_SECONDS = 14 * 60  # Lambda itself stops after 15 minutes
CODE_FILE = "xl/vbaProject.bin"  # where an .xlsm file keeps its macros
FORMATS = {".xlsx": "Calc MS Excel 2007 XML", ".xlsm": "Calc MS Excel 2007 VBA XML"}

START = rf"^[ \t]*(?:(?:Public|Private)[ \t]+)?(?:Static[ \t]+)?(Sub|Function)[ \t]+{MACRO}\b"
HAS_MACRO = re.compile(START, re.I | re.M)
# The macro's first line, the lines inside it, and its last line. This doesn't match
# a first line that carries on below, or one that has the whole macro on it.
WHOLE_MACRO = re.compile(
    rf"({START}(?:(?!End[ \t]+(?:Sub|Function)).)*(?<!_)\n)((?:.*\n)*?)([ \t]*End[ \t]+\2\b)",
    re.I | re.M,
)
# LibreOffice says nothing when a macro fails. So this makes the macro pass its error
# on, with the line number, to orchestrator_run, which returns it to Python.
PASS_ERROR_ON = r"""\1On Error GoTo orchestrator_failed
\3Exit \2
orchestrator_failed:
Err.Raise Err.Number, , Erl & "|" & Err.Description
\4"""
CALLER = f"""
Public Sub orchestrator_events_off()
Application.EnableEvents = False
End Sub
Public Function orchestrator_run() As String
On Error GoTo failed
Application.EnableEvents = True
{MACRO}
orchestrator_run = "done"
Exit Function
failed:
orchestrator_run = "failed:" & Err.Description
End Function
"""


class MacroError(Exception):
    """The macro didn't work. The page shows this text."""


def soffice(home, *options):
    """Start LibreOffice without a screen. It keeps its settings in the folder home."""
    return subprocess.Popen(
        [
            "soffice", "--headless", "--norestore", "--nodefault",
            f"-env:UserInstallation={Path(home).as_uri()}", *options,
        ],
        # Only what it needs, so that a macro isn't handed the Lambda's AWS keys
        env={"HOME": home, "TMPDIR": home, "PATH": os.environ["PATH"], "LANG": "C.UTF-8"},
        cwd=home,
        start_new_session=True,
    )


def stop(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass  # It has stopped already.
    process.wait()


def connect(process, pipe):
    """Wait until LibreOffice is ready, and return the object that opens files."""
    here = uno.getComponentContext()
    resolver = here.ServiceManager.createInstance("com.sun.star.bridge.UnoUrlResolver")
    while process.poll() is None:
        try:
            there = resolver.resolve(f"uno:{pipe};StarOffice.ComponentContext")
        except NoConnectException:
            time.sleep(0.1)
        else:
            return there.ServiceManager.createInstance("com.sun.star.frame.Desktop")
    raise RuntimeError("LibreOffice didn't start.")


def prepare_code(document):
    """Add the error handling to the macro's module, and return a way to call it."""
    libraries = document.BasicLibraries
    library_name = libraries.ProjectName
    code = {}
    if libraries.hasByName(library_name):  # not if the file has no code at all
        library = libraries.getByName(library_name)
        code = {name: library.getByName(name) for name in library.ElementNames}
    found = [name for name in code if HAS_MACRO.search(code[name])]
    if not found:
        raise MacroError(f"There is no macro named {MACRO} in this file.")
    # An ordinary module comes before the code behind a sheet, as in Excel.
    module = min(found, key=lambda name: "VBADocumentModule" in code[name])
    lines = code[module].split("\n")

    code[module] = WHOLE_MACRO.sub(PASS_ERROR_ON, code[module]) + CALLER
    for name, text in code.items():
        # LibreOffice can't read the word PtrSafe, which only matters on Windows.
        text = re.sub(r"\bDeclare[ \t]+PtrSafe\b", "Declare", text, flags=re.I)
        library.replaceByName(name, text)

    def call(function):
        address = f"{library_name}.{module}.{function}?language=Basic&location=document"
        provider = document.getScriptProvider()
        try:
            return provider.getScript(f"vnd.sun.star.script:{address}").invoke((), (), ())[0]
        except ScriptFrameworkErrorException:
            return None  # LibreOffice couldn't read the module.

    def explain(text):
        number, _, reason = " ".join(text.split()).rpartition("|")
        reason = re.sub(r"^An exception occurred Type: \S+ Message: ", "", reason)
        if reason in ("", "."):
            reason = "LibreOffice can't do this."
        if not number.isdigit():
            return f"{MACRO} stopped: {reason}"
        # LibreOffice puts two lines above the code, and PASS_ERROR_ON adds one.
        line = int(number) - 3
        return f"{MACRO} stopped at line {line} of {module} ({lines[line + 1].strip()}): {reason}"

    return module, call, explain


def is_open(document, window):
    """False if the macro closed the file, or closed LibreOffice."""
    try:
        window.Toolkit.processEventsToIdle()  # Closing happens just after the macro.
        return document.Sheets is not None
    except LibreOfficeError:
        return False


def run_and_save(desktop, path):
    """Run the macro and save the file. Return the saved file and its code names."""
    options = (
        PropertyValue(Name="Hidden", Value=True),
        PropertyValue(Name="MacroExecutionMode", Value=4),  # 4: macros may run
    )
    try:
        document = desktop.loadComponentFromURL(path.as_uri(), "_blank", 0, options)
    except IllegalArgumentException:
        document = None
    if document is None:
        raise MacroError(
            "LibreOffice can't open this file. It must be an Excel file without a password."
        )
    module, call, explain = prepare_code(document)
    # The names that link the workbook and each sheet to their code
    sheets = [(sheet, sheet.CodeName) for sheet in document.Sheets]
    names = [document.CodeName, *(name for _, name in sheets)]

    # Many commands need a window. Events are off while it opens, so Workbook_Open
    # doesn't run: btn_run_macro is the only macro that this job starts.
    call("orchestrator_events_off")
    frame = document.CurrentController.Frame
    window = frame.ContainerWindow
    window.setVisible(True)
    frame.activate()

    outcome = call("orchestrator_run")
    if outcome is None:
        raise MacroError(f"LibreOffice can't read all of the code in {module}.")
    if outcome.startswith("failed:"):
        raise MacroError(explain(outcome.removeprefix("failed:")))
    if is_open(document, window):
        # LibreOffice can give a new sheet a code name that another sheet has already.
        # So only keep the names of the sheets that were there before the macro.
        old = {(sheet.Name, name) for sheet, name in sheets}
        names = [document.CodeName]
        for sheet in document.Sheets:
            names.append(sheet.CodeName if (sheet.Name, sheet.CodeName) in old else "")
        document.store()
        path = Path(uno.fileUrlToSystemPath(document.URL))  # new after a SaveAs
    return path, names


def use_libreoffice(home, path):
    # Each job has its own name here. The LibreOffice of the job before takes a moment
    # to close, and with the same name, this job could reach that one by mistake.
    pipe = f"pipe,name={Path(home).name};urp"
    process = soffice(home, f"--accept={pipe}")
    too_slow = threading.Event()
    timer = threading.Timer(LIMIT_SECONDS, lambda: (too_slow.set(), stop(process)))
    timer.start()
    try:
        return run_and_save(connect(process, pipe), path)
    except DisposedException:  # LibreOffice is gone
        if too_slow.is_set():
            text = f"{MACRO} didn't finish in {LIMIT_SECONDS // 60} minutes."
        else:
            text = f"LibreOffice crashed while it ran {MACRO}."
        raise MacroError(text) from None
    finally:
        timer.cancel()
        stop(process)


def new_files(folder, original):
    """The files that the macro made or changed."""
    return [
        file
        for file in folder.rglob("*")
        if file.is_file()
        and ".~lock." not in file.name  # LibreOffice's own, for an open file
        and not filecmp.cmp(file, original, shallow=False)
    ]


def fix_format(home, file):
    """SaveAs in a macro writes the old .xls format, whatever the file's name says."""
    if file.suffix in FORMATS and not is_zipfile(file):
        old = shutil.copy(file, Path(home, "old.xls"))
        new_type = f"{file.suffix[1:]}:{FORMATS[file.suffix]}"
        soffice(home, "--convert-to", new_type, "--outdir", home, old).wait(60)
        shutil.copy(Path(home, f"old{file.suffix}"), file)


def put_code_back(saved, original, names):
    """LibreOffice saves the macros in a way that Excel can't run. Undo that."""
    with ZipFile(original) as before, ZipFile(saved) as after:
        parts = {name: after.read(name) for name in after.namelist()}
        if CODE_FILE not in parts:
            return  # saved as .xlsx, which has no macros
        parts[CODE_FILE] = before.read(CODE_FILE)
    links = [("xl/workbook.xml", "workbookPr")]
    links += [(f"xl/worksheets/sheet{n}.xml", "sheetPr") for n in range(1, len(names))]
    for (part, tag), name in zip(links, names):
        if name and part in parts:
            new = f'<{tag} codeName="{name}" '.encode()
            parts[part] = parts[part].replace(f"<{tag} ".encode(), new, 1)
    with ZipFile(saved, "w", ZIP_DEFLATED) as file:
        for name, data in parts.items():
            file.writestr(name, data)


def run(original, work):
    """Run the macro in a copy of the file. Return {name: file} of the results."""
    folder = Path(work, "files")
    folder.mkdir()
    path = Path(shutil.copy(original, folder))
    # LibreOffice sees Path & "\report.csv" as a file named "files\report.csv", which
    # is beside the folder. So look for results in both places.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        saved, names = use_libreoffice(home, path)
        files = new_files(Path(work), original)
        for file in files:
            fix_format(home, file)
    if saved in files:
        put_code_back(saved, original, names)
    if not files:
        raise MacroError(f"{MACRO} closed the file without saving it.")
    return {
        str(file.relative_to(work)).replace("\\", "/").removeprefix("files/"): file
        for file in files
    }


def handler(job, context):
    bucket, key = os.environ["DATA_BUCKET"], job["input_key"]
    try:
        if not key.endswith(".xlsm"):
            raise MacroError("Choose an .xlsm file. Other files can't have a macro.")
        with tempfile.TemporaryDirectory() as inbox, tempfile.TemporaryDirectory() as work:
            original = Path(inbox, key.rsplit("/", 1)[-1])
            s3.download_file(bucket, key, str(original))
            for name, file in run(original, work).items():
                s3.upload_file(str(file), bucket, f"outputs/{job['job_id']}/{name}")
    except MacroError as error:
        return {"error": str(error)}
    return {"error": ""}


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        try:
            for name, file in run(Path(sys.argv[1]), work).items():
                target = Path(sys.argv[2], name)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(file, target)
                print("Saved", target)
        except MacroError as error:
            sys.exit(str(error))
