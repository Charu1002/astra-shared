@echo off

REM ================================
REM Java
REM ================================
set JAVA_HOME=C:\Program Files\Java\jdk-21.0.10
set PATH=%JAVA_HOME%\bin;%PATH%

REM ================================
REM Admin Bootstrap
REM ================================
set KEYCLOAK_ADMIN=admin
set KEYCLOAK_ADMIN_PASSWORD=netsim15.0

REM ================================
REM Hostname & Proxy
REM ================================
set KC_HOSTNAME=auth.netsim-astra.com
set KC_PROXY=edge

REM ================================
REM HTTP Mode (Behind Nginx)
REM ================================
set KC_HTTP_ENABLED=true

REM ================================
REM Path Required (/auth)
REM ================================
set KC_HTTP_RELATIVE_PATH=/auth

REM ================================
REM Optional DB (remove if using dev DB)
REM ================================
REM set KC_DB=postgres
REM set KC_DB_URL=jdbc:postgresql://localhost:5432/keycloak
REM set KC_DB_USERNAME=keycloak
REM set KC_DB_PASSWORD=password

REM ================================
REM Start Keycloak
REM ================================
cd /d C:\Apps\Keycloak-ss\bin

.\kc.bat start --http-enabled=true --http-relative-path=/auth --proxy-headers=xforwarded --proxy-trusted-addresses="127.0.0.1,::1,172.31.17.151" --hostname="https://auth.netsim-astra.com/auth" --hostname-strict=false --hostname-backchannel-dynamic=true