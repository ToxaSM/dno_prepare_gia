%global _build_id_links none
%global __os_install_post %{nil}

Name:           dno-gia
Version:        %{app_version}
Release:        1
Summary:        GIA workstation preparation for MOS Desktop 12
Group:          System/Configuration/Other
Packager:       DNO IT
License:        LicenseRef-DNO-IT AND MIT
URL:            https://github.com/ToxaSM/dno_prepare_gia
ExclusiveArch:  x86_64
AutoReqProv:    no
Requires:       bash, python3, tkinter3, python3-rpm, polkit, dnf, openssl, tar, gzip
Requires:       (setup-gia or setup-gia-9)
Recommends:     setup-gia
Requires:       mos-scanner-prepare, x11-server-xvfb, xwininfo, xauth
Requires:       kde-cli-tools, kde-print-manager, udisks2, util-linux
Recommends:     bubblewrap, createrepo_c, dnf-plugins-core

%description
Desktop application to prepare examination workstations, check programming
environments and manage local backups on MOS Desktop 12.

%install
install -d "%{buildroot}/opt/dno-gia" "%{buildroot}%{_datadir}/applications" \
    "%{buildroot}%{_datadir}/polkit-1/actions" "%{buildroot}%{_docdir}/dno-gia" "%{buildroot}%{_bindir}"
for file in "%{runtime}"/*; do
    [ -f "$file" ] && [ ! -L "$file" ] || continue
    case "${file##*/}" in
        dno-gia) install -m 755 "$file" "%{buildroot}%{_bindir}/" ;;
        dno-gia.desktop) install -m 644 "$file" "%{buildroot}%{_datadir}/applications/" ;;
        ru.dno.gia.policy) install -m 644 "$file" "%{buildroot}%{_datadir}/polkit-1/actions/" ;;
        README.md|TKDND-LICENSE) install -m 644 "$file" "%{buildroot}%{_docdir}/dno-gia/" ;;
        install_mos12.sh) ;;
        libtkdnd*.so)
            install -m 644 "$file" "%{buildroot}/opt/dno-gia/"
            strip --strip-unneeded "%{buildroot}/opt/dno-gia/${file##*/}"
            ;;
        *.sh|gia-admin) install -m 755 "$file" "%{buildroot}/opt/dno-gia/" ;;
        *) install -m 644 "$file" "%{buildroot}/opt/dno-gia/" ;;
    esac
done

%post
# Remove the old ZIP launcher only when it is identical to the packaged one.
legacy=/usr/local/share/applications/dno-gia.desktop
if [ -f "$legacy" ] && [ ! -L "$legacy" ] && cmp -s "$legacy" "%{_datadir}/applications/dno-gia.desktop"; then
    rm -f -- "$legacy"
fi

%files
/opt/dno-gia
%{_bindir}/dno-gia
%{_datadir}/applications/dno-gia.desktop
%{_datadir}/polkit-1/actions/ru.dno.gia.policy
%doc %{_docdir}/dno-gia/README.md
%license %{_docdir}/dno-gia/TKDND-LICENSE
