'use strict';

// Point d'entree : Fabric charge la liste des contrats exportee ici.
const FedTrace = require('./lib/fedtrace');

module.exports.FedTrace = FedTrace;
module.exports.contracts = [FedTrace];
