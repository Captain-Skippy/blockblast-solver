# NixOS alternative to the pip setup. Keep the C/C++ runtime, zlib and
# Python extensions together in the same environment.
{ pkgs ? import <nixpkgs> {} }:
pkgs.mkShell {
  packages = [
    pkgs.gcc
    pkgs.gnumake
    (pkgs.python3.withPackages (p: [ p.numpy p.pillow p.pytest ]))
  ];
  CFLAGS = "-O3";
}
