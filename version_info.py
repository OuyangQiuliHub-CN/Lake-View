
# UTF-8
#
# For more details about fixed file info 'ffi' see:
# http://msdn.microsoft.com/en-us/library/ms646997.aspx
VSVersionInfo(
  ffi=FixedFileInfo(
    # filevers and prodvers should be always a tuple with four items: (1, 2, 3, 4)
    # Set not needed items to zero 0.
    filevers=(1, 8, 0, 0),
    prodvers=(1, 8, 0, 0),
    # Contains a bitmask that specifies the valid bits 'flags'r
    mask=0x3f,
    # Contains OS and subsystem information.
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    # Creation date and time stamps.
    date=(0, 0)
    ),
  kids=[
    StringFileInfo(
      [
      StringTable(
        u'080404B0',
        [        StringStruct(u'FileVersion', u'1.5.0'),
        StringStruct(u'ProductVersion', u'1.5.0'),
        StringStruct(u'CompanyName', u'OuyangQiuli'),
        StringStruct(u'FileDescription', u'Lake View'),
        StringStruct(u'ProductName', u'Lake View'),
        StringStruct(u'InternalName', u'view'),
        StringStruct(u'OriginalFilename', u'view.exe'),
        StringStruct(u'LegalCopyright', u'Copyright (C) 2026')])
      ]),
    VarFileInfo([VarStruct(u'Translation', [2052, 1200])])
  ]
)
