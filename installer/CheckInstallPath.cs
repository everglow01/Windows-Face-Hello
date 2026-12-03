// Runs from Setup's private temporary directory before writing or running the payload.
using System;
using System.IO;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;

internal static class CheckInstallPath
{
    const string Admins = "S-1-5-32-544", SystemSid = "S-1-5-18";
    const string TrustedInstaller = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464";

    static bool Trusted(string sid)
    {
        return sid == Admins || sid == SystemSid || sid == TrustedInstaller;
    }

    internal static bool SafeAcl(RawSecurityDescriptor sd, bool ancestor, bool commonData)
    {
        if (sd.Owner == null || !Trusted(sd.Owner.Value) || sd.DiscretionaryAcl == null) return false;
        // Creating a sibling in an ancestor (e.g. C:\) cannot replace our protected child.
        var forbidden = FileSystemRights.Delete | FileSystemRights.DeleteSubdirectoriesAndFiles |
            FileSystemRights.ChangePermissions | FileSystemRights.TakeOwnership;
        // Windows grants Users attribute writes on ProgramData itself. Its protected
        // children still require their own ACL checks and cannot be replaced through it.
        if (!ancestor || !commonData)
            forbidden |= FileSystemRights.WriteAttributes | FileSystemRights.WriteExtendedAttributes;
        if (!ancestor) forbidden |= FileSystemRights.Write;
        const int genericWriteOrAll = 0x50000000;
        foreach (GenericAce entry in sd.DiscretionaryAcl)
        {
            var ace = entry as QualifiedAce;
            if (ace == null) return false;
            if (ace.AceQualifier != AceQualifier.AccessAllowed || Trusted(ace.SecurityIdentifier.Value)) continue;
            bool inheritOnly = (ace.AceFlags & AceFlags.InheritOnly) != 0;
            if (inheritOnly && (ancestor || ace.SecurityIdentifier.IsWellKnown(WellKnownSidType.CreatorOwnerSid))) continue;
            if ((ace.AccessMask & ((int)forbidden | genericWriteOrAll)) != 0) return false;
        }
        return true;
    }

    static void CheckEntry(FileSystemInfo entry, bool ancestor)
    {
        if ((entry.Attributes & FileAttributes.ReparsePoint) != 0)
            throw new IOException("Directory or file link: " + entry.FullName);
        var dir = entry as DirectoryInfo;
        const AccessControlSections sections = AccessControlSections.Owner | AccessControlSections.Access;
        FileSystemSecurity security = dir != null ? (FileSystemSecurity)dir.GetAccessControl(sections)
            : ((FileInfo)entry).GetAccessControl(sections);
        bool commonData = String.Equals(entry.FullName, Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
                                        StringComparison.OrdinalIgnoreCase);
        if (!SafeAcl(new RawSecurityDescriptor(security.GetSecurityDescriptorBinaryForm(), 0), ancestor, commonData))
            throw new IOException("Unsafe owner or write permissions: " + entry.FullName);
    }

    static void EnsureDirectory(DirectoryInfo dir, bool ancestor, bool privateData)
    {
        if (dir.Parent != null) EnsureDirectory(dir.Parent, true, privateData);
        if (!dir.Exists)
        {
            var acl = new DirectorySecurity();
            string dacl = "O:BAD:P(A;OICI;FA;;;BA)(A;OICI;FA;;;SY)";
            if (!privateData) dacl += "(A;OICI;GRGX;;;BU)";
            acl.SetSecurityDescriptorSddlForm(dacl);
            dir.Create(acl);
            dir.Refresh();
        }
        CheckEntry(dir, ancestor);
    }

    [StructLayout(LayoutKind.Sequential)]
    struct FileDetails
    {
        public uint Attributes;
        public System.Runtime.InteropServices.ComTypes.FILETIME Created, Accessed, Written;
        public uint Volume, SizeHigh, SizeLow, Links, IndexHigh, IndexLow;
    }
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool GetFileInformationByHandle(SafeFileHandle file, out FileDetails details);

    static void CheckTree(DirectoryInfo dir)
    {
        foreach (var entry in dir.EnumerateFileSystemInfos())
        {
            CheckEntry(entry, false);
            var child = entry as DirectoryInfo;
            if (child != null) CheckTree(child);
            else using (var f = File.Open(entry.FullName, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
            {
                FileDetails details;
                if (!GetFileInformationByHandle(f.SafeFileHandle, out details) || details.Links != 1)
                    throw new IOException("Cannot verify a single file link: " + entry.FullName);
            }
        }
    }

    static void Check(string path, bool upgrade, string backupRoot)
    {
        var dir = new DirectoryInfo(Path.GetFullPath(path));
        var drive = new DriveInfo(dir.Root.FullName);
        if (dir.Parent == null || drive.DriveType != DriveType.Fixed || drive.DriveFormat != "NTFS")
            throw new IOException("Choose an application folder on a local NTFS volume.");
        foreach (var special in new[] { Environment.SpecialFolder.Windows, Environment.SpecialFolder.CommonApplicationData,
            Environment.SpecialFolder.ProgramFiles, Environment.SpecialFolder.ProgramFilesX86,
            Environment.SpecialFolder.CommonProgramFiles, Environment.SpecialFolder.CommonProgramFilesX86 })
        {
            string reserved = Environment.GetFolderPath(special);
            if (String.Equals(dir.FullName.TrimEnd('\\'), reserved, StringComparison.OrdinalIgnoreCase) ||
                ((special == Environment.SpecialFolder.Windows || special == Environment.SpecialFolder.CommonApplicationData)
                  && dir.FullName.StartsWith(reserved + "\\", StringComparison.OrdinalIgnoreCase)))
                throw new IOException("Choose a dedicated application folder.");
        }
        EnsureDirectory(dir, false, false);
        if (upgrade) CheckTree(dir);
        else using (var entries = dir.EnumerateFileSystemInfos().GetEnumerator())
        {
            if (entries.MoveNext()) throw new IOException("Choose an empty application folder.");
        }
        if (upgrade) EnsureDirectory(new DirectoryInfo(backupRoot), false, true);
    }

    static int Main(string[] args)
    {
        if (args.Length != 4) return 1;
        try { Check(args[0], args[1] == "upgrade", args[2]); return 0; }
        catch (Exception ex) { File.WriteAllText(args[3], ex.Message, System.Text.Encoding.Unicode); return 1; }
    }
}
