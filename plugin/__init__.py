__license__ = 'GPL v3'

from calibre.customize import InterfaceActionBase


class PiSyncCheckPlugin(InterfaceActionBase):
    name = 'Pi Sync Check'
    description = 'Compare two copies of a Calibre library. Read-only: it never changes either one.'
    supported_platforms = ['windows', 'osx', 'linux']
    author = 'Phil Newman'
    version = (0, 1, 0)
    minimum_calibre_version = (6, 0, 0)
    actual_plugin = 'calibre_plugins.pi_sync_check.ui:PiSyncCheckAction'

    def is_customizable(self):
        return False
