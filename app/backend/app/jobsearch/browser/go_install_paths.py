"""The names of the browser maker's folders as they sit on disk, kept apart from the code that looks for the browser.
Data only: a constant here is the name of a folder or an app bundle, not a site, and `go.find_chrome` builds its paths
from them."""

#: macOS: the app bundle's folder and the executable inside it.
MAC_APP_FOLDER = "Google Chrome.app"
MAC_EXECUTABLE = "Google Chrome"
#: Windows: the folder under Program Files (or the user's local app data) that holds the browser's own folder.
WINDOWS_MAKER_FOLDER = "Google"
