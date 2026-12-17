# restcollector_settings.conf: the app's own settings.
#
# Change them on the app's Configuration page. They are read by the modular input at the
# start of each run, so a change applies to runs that start after it is saved and needs
# no restart.

[logging]
loglevel = DEBUG | INFO | WARNING | ERROR
* The level of the lines the modular input writes to restcollector.log (index _internal).
* DEBUG adds a line for each request and each page (never a URL, a header or a value).
* WARNING and ERROR leave out each run's summary line.
* Applies to the modular input only. The REST endpoints' audit lines are always written.
* Case does not matter. Any other value is ignored with one warning and INFO is used.
* Default: INFO
