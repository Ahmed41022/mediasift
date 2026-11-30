"""The desktop window. It uses ``mediasift.api`` and ``mediasift.core`` only.

Conventions every module here follows:

- The open library lives on the thread of a ``LibraryWorker``; widgets never call it
  directly. They ``submit`` work and get the result back on the GUI thread.
- Pictures are decoded with ``api.load_image``, which needs no library, so it may run in a
  thread pool.
- Every visible string goes through ``mediasift.gui.i18n.tr``.
- Nothing here opens a modal dialog without a way for tests to replace it.
"""
