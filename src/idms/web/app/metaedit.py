import os
import json
import logging
from flask import render_template, Blueprint, request, jsonify, current_app
from flask_login import current_user
from idms.web.app.utils.projectdb_api import rest_call
from idms.web.app.utils import cached_iqry
from idms.common.irods.irods_sessions import irods_manager
from idms.common.irods.irods_structured_metadata import (
    get_all_namespaces,
    get_json_from_collection,
    add_json_to_object,
    remove_json_from_object
)
from irods.models import CollectionMeta
from irods.exception import CollectionDoesNotExist, DataObjectDoesNotExist
from pathlib import Path


from idms.common.constants.constants import (
    INTENDED_USE
)

from idms.common.model.dataclasses import (
    Namespace
)


bp = Blueprint('metaedit', __name__, url_prefix='/metaedit')

@bp.route('/metadata_editor')
def metadata_editor():
    collection = request.args.get("collection", '', type=str)
    project_name = request.args.get('project')
    edit_allowed = request.args.get('edit_allowed', False)

    # Actually the metadata-editor is less of a generic metadata editor and more of a schema-form-editor.
    # It ONLY allows editing of metadata for which a schema is defined, usually on the project level.
    # that's why we have such a close relation to default-collection, project-details etc.

    project_details, _ = rest_call('GET', 'projects/{}'.format(project_name))
    default_values_collection = project_details.get('default_collection', '')
    selectedSchema = None 
    return render_template('collectionmeta.html',
                             collection=collection,                                         #we store data on it
                             default_values_collection=default_values_collection,
                             project_name=project_name,                                     #defines search path for schematas
                             selectedSchema=selectedSchema,
                             edit_allowed=edit_allowed
                            )


def schemaPaths(name: str) -> str:
    defaults = {
        'SCHEMATA_BASE_PATH': 'system/schemata',
        'DATASET_SCHEMATA_PATH': 'datasets',
        'PROJECT_SCHEMATA_PATH': 'projects',
        'REFERENCE_DATASET_SCHEMATA_PATH': 'referencedata'
    }
    if name in defaults:
        return current_app.config.get(name, defaults[name])
    raise AttributeError


def get_schemata(schema_collection):
    """ Return list of all schemata from the leaf down to the base collection
        as a dictionary:
        {
            schema-name : schema-location
            TODO: what if the same name is on different levels
        }
    """
    def get_schemata_in_coll(coll):
        result = {}
        for obj in coll.data_objects:
            schema_path = Path(obj.name)
            # Only display .json
            if schema_path.suffix != '.json':
                continue
            result[schema_path.stem] = f"{coll.path}/{obj.name}"
        return result

    result = {}
    schema_collection_path = Path('/', current_user.irods_zone, schema_collection)
    with irods_manager.session(current_user) as session:
        while schema_collection_path != '/' and schema_collection_path != Path('/', current_user.irods_zone, schemaPaths('SCHEMATA_BASE_PATH')).parent:
            try:
                schema_coll = session.collections.get(str(schema_collection_path))
                result.update(get_schemata_in_coll(schema_coll))
            except CollectionDoesNotExist as e:
                continue
            finally:
                # go up one level in the collection tree
                schema_collection_path = schema_collection_path.parent
    return result


# ------------------------------------------------------
@bp.route('/schemata_and_namespaces')
def generate_display_schemata_and_namespaces():
    """ Returns a list of display information for the bootstrap-table, containing all available schemata
        and all namespaces currently in use for which a schema is defined.
        Depending on type, the namespace-identifier might need to be prefixed as well.

        Request parameter is the upload path
        Returns a bootstraptable data structure like:
        {
        'rows': [
                    {'display_name': original name of schema, without any prefix, used for display,
                    'namespace': should be "name" or "identifier"
                    'contains_data': True or False,
                    'intended_use: schema is used in this specific context
                    'schemapath': location of the schema definition,
                    'selectable': whether the schema is selectable
                    'display_order': order to display the schemata
                }, {...}
            ]
        }

        Input: project
               collection
               intended_use  (the type of namespace PROJECT, DATASET_DEFAULTS, DATASET) determines where to start searching for schemata
               show_independent_namespaces
    """
    project_name = request.args.get('project_name', '')
    values_collection = request.args.get('collection')
    # the next two parameters determine hich kind of schematas are displayed, ONLY Schemata or also Namespaces independed of Schemata
    intended_use = request.args.get('intended_use', None)
    show_independent_namespaces = request.args.get('show_independent_namespaces', 'False') == 'True'

    schemata_search_path = Path('/', current_user.irods_zone, schemaPaths('SCHEMATA_BASE_PATH'))

    if intended_use == INTENDED_USE.DATASET:
        schemata_search_path /= Path(schemaPaths('DATASET_SCHEMATA_PATH'), project_name)
    elif intended_use == INTENDED_USE.MANUAL_UPLOAD:
        schemata_search_path /= Path(schemaPaths('DATASET_SCHEMATA_PATH'), project_name)
    elif intended_use == INTENDED_USE.PROJECT:
        schemata_search_path /= Path(schemaPaths('PROJECT_SCHEMATA_PATH'), project_name)
    elif intended_use == INTENDED_USE.DATASET_DEFAULTS:
        schemata_search_path /= Path(schemaPaths('DATASET_SCHEMATA_PATH'), project_name)
    elif intended_use == INTENDED_USE.REFERENCE_DATASET:
        schemata_search_path /= Path(schemaPaths('REFERENCE_DATASET_SCHEMATA_PATH'), project_name)
    else:
        schemata_search_path = None #this should be the case if we don't want to see any schemata and really only want to see existing namespaces

    display_rows = []

    # Retrieve all the namespaces in use on this collection that have a schema associated!
    # It's possible we will filter here by type/use_case later
    with irods_manager.session(current_user) as session:
        # we could also add disabled namespaces: https://examples.bootstrap-table.com/#column-options/checkbox-disabled.html#view-html

        # Namespaces have unique identifiers, so this will just convert the list into a dict=
        # We need either ALL namespaces with a schemapath OR those with schemapath AND the correct type
        usable_namespaces = {
            ns.identifier: ns
            for ns in get_all_namespaces(session, values_collection)
            if ns.schemapath # no schemapath: it's definitely not usable
            and (
                ( show_independent_namespaces and not ns.intended_use )  # namespace has no type and we want 'free' namespaces
                or ( ns.intended_use == intended_use )  # or it has a type we want
            )
        }

    all_namespaces_in_use = usable_namespaces.keys()

    # Make a list of all the namespaces for schemata we are already displaying, this is necessary to avoid displaying them a second time as a namespace
    already_displayed_namespaces = []
    # FIRST: all the schemata that are available, with or without actual data, in order of deepness/specificity
    if schemata_search_path:
        # Retrieve all the available schemata for this project (even if no data on collection yet)
        available_schemata = get_schemata(schemata_search_path)
        for k, v in available_schemata.items():
            # the schemata we found will create new namespaces. Those namespace-identifiers need to be prefixed by the schema-type,
            # this will make the namespace-identifier for schema 'rivm' into 'dataset_defaults_rivm' or 'project_rivm'
            prefixed_namespace_identifier = k
            if intended_use and not intended_use == INTENDED_USE.DATASET:
                prefixed_namespace_identifier = f"{intended_use}_{k}"
            already_displayed_namespaces.append(prefixed_namespace_identifier)
            display_rows.append(
                {
                    'display_name': k,
                    'namespace': prefixed_namespace_identifier,
                    'contains_data': prefixed_namespace_identifier in all_namespaces_in_use,
                    'intended_use': intended_use,
                    'schemapath': v,
                    'selectable': True,
                    'display_order': v.count('/')
                }
            )

    # SECOND: all namespaces that have a schema-path but havent been handled yet!
    if show_independent_namespaces:
        for k, ns in usable_namespaces.items():
            if k in already_displayed_namespaces:
                # this namespace is already shown as one of the available schemata
                continue
            # since its a usable_namespace (i.e. has a schema-path) we can add it now:
            display_rows.append(
                {
                    'display_name': k,
                    'namespace': k,
                    'contains_data': False,
                    'intended_use': None,
                    'schemapath': ns.schemapath,
                    'selectable': ns.schemapath is not None,  #later we could also display namespaces without schemapath!
                    'display_order': 9999        #just put them at the end
                }
            )

    return jsonify({'rows': display_rows})


@bp.route('_store_metadata', methods=['POST'])
def store_metadata():
    """ Stores the metadata provided by the data structure
        under the schema <schemapath> on a collection
        data can be empty if deleting all metadata in a form!
    """
    collection = request.json.get('collection')
    data = request.json.get('data')
    schemapath = request.json.get('schemapath')
    namespace = request.json.get('namespace')
    intended_use = request.json.get('intended_use', None)

    if not (collection and schemapath and namespace):
        return jsonify({}), 500
    try:
        with irods_manager.session(current_user) as session:
                add_json_to_object(session, collection, data, namespace, schemapath=schemapath, intended_use=intended_use)
        return jsonify({'result': 'OK'}), 200
    except Exception as e:
        logging.error(f'Not allowed to edit this metadata: {e}')
        return jsonify({}), 500


@bp.route('_remove_namespace_from_collection', methods=['POST'])
def remove_namespace_from_collection():
    """ remove namespace from a collection

        args:
            namespace: default schema attribute or in use attribute
            collection: collection path
    """
    namespace = request.json.get('namespace')
    collection = request.json.get('collection')

    if not (collection and namespace):
        return jsonify({}), 500

    try:
        with irods_manager.session(current_user) as session:
            remove_json_from_object(session, collection, namespace)
        return jsonify({ 'result': 'OK' }), 200
    except Exception as e:
        logging.error(f'Not allowed to remove schemata: {e}')
        return jsonify({}), 500


def remove_all_constraints(schema_json :dict) ->dict:
    '''
    Recursively remove all `required` constraints from a JSON Schema.
    Also set minItems to 0.
    Works for nested objects, as well as the root required field.
    For use in default schemata, where no fields should be required

    input: json schema
    output: json schema without required fields and with minItems = 0
    '''

    # check keys on top level
    if isinstance(schema_json, dict):
        for key, value in schema_json.items():
            if key == "required" and isinstance(value, list):
                schema_json[key] = []
            if key == "minItems" and isinstance(value, int):
                schema_json[key] = 0
            if key == "minLength" and isinstance(value, int):
                schema_json[key] = 0
            if key == "type" and isinstance(value, list):
                schema_json[key].append("null")  #allow empty text fields
            if key == "type" and isinstance(value, str):
                schema_json[key] = [value,"null"]  #allow empty text fields
            else:
                # check lower level items (nested)
                remove_all_constraints(value)

    # check items in a list, and inspect them separately
    elif isinstance(schema_json, list):
        for item in schema_json:
            remove_all_constraints(item)

    return schema_json


def remove_specific_constraints(schema_json :dict, keys :list = None) ->dict:
    '''
    Recursively remove specific `required` constraints from a JSON Schema if they are in a list of keys
    This keys can be listed in "required": or have the property "minItems": >0
    Works for nested objects, as well as the root required field.
    For use for infered metadata fields, that are not manually iput, but are requirred in the original schema

    input:  schema_json: the json schema
            keys: list of keys in schema_json to limit the removal of constraints to

    output: json schema without specific required constraints
    '''

    # No keys, return original schema
    if keys == None or keys == []:
        return schema_json

    # check keys on top level
    if isinstance(schema_json, dict):

        # Remove specific keys from "required"
        if "required" in schema_json and isinstance(schema_json["required"], list):
            schema_json["required"] = [field for field in schema_json["required"] if field not in keys]

        # Traverse properties while knowing the property name, these could be nested!
        if "properties" in schema_json and isinstance(schema_json["properties"], dict):

            for prop_name, prop_schema in schema_json["properties"].items():

                if not prop_name in keys:
                    continue
                if "minItems" in prop_schema:
                    prop_schema["minItems"] = 0

                # check the nested items for constraints
                remove_specific_constraints(prop_schema, keys)

    # check items in a list of dicts, and inspect them one by one
    elif isinstance(schema_json, list):
        for item in schema_json:
            remove_specific_constraints(item, keys)

    return schema_json


@bp.route('_get_schema_and_data', methods=['GET'])
def get_schema_and_data():
    """ Retrieve a metadata schema, the uiSchema
    and the already existing metadata for the schema
    and determine whether default metadata was used in the form

    Params:
        schemapath: path to the schema dataobject
        collection: path to the collection
        remove_constraints: boolean, if displaying/editing default data constraints need to be deactivated to allow partial data!

    Error handling:
        Errors will be displayed in the interface
        5 kind of errors can occur:
            1) json.loads() error (invalid json)
            2) reactJSON.Parse() error (valid json, not readable in React)
                -> displayed in form
            3) ui_json.loads() error
            4) ui_json Parse error
                -> displayed in form
            5) validation error in JSON (conditions are not met)
                -> displayed and highlighted in Form
    """
    schema = "{}"
    ui_schema = "{}"
    data = "{}"

    namespace = request.args.get('namespace')
    values_collection = request.args.get('collection')
    schemapath = request.args.get('schemapath')
    default_values_collection = request.args.get('default_values_collection')
    intended_use = request.args.get('intended_use')

    with irods_manager.session(current_user) as session:
        obj = session.data_objects.get(schemapath)

        with obj.open('r') as f:
            schema = f.read().decode('UTF-8')

            # the json schema is always provided and should be readable
            try:
                schema_json = json.loads(schema)
            except json.JSONDecodeError as e:
                logging.error(f"Invalid schema JSON: {schemapath}: {e}")
                return jsonify({
                    'error': f'Invalid schema JSON: {schemapath.split('/')[-1]}. Fixing the JSON will enable you to add or edit metadata',
                    'details': str(e)
                }), 400
            except Exception as e:
                logging.error(f"Error loading schema JSON: {schemapath}: {e}")
                return jsonify({
                    'error': f'Error loading schema JSON: {schemapath.split('/')[-1]}',
                    'details': str(e)
                }), 500

            # Remove specific required constraints from specific schemata
            # if metadata is inferred by other sys:: metadata fields, for example sys::dataset_id
            metadata_infered = current_app.config.get('METADATA_INFERED', {})
            for schemaname, keys in metadata_infered.items():
                if schemapath.endswith(schemaname):
                    schema_json = json.loads(schema)
                    schema_json = remove_specific_constraints(
                        schema_json, keys
                    )
                    schema = json.dumps(schema_json)

            # Remove all required constraints for dataset default metadata
            if intended_use == 'DATASET_DEFAULTS':
                schema_json = json.loads(schema)
                schema_json = remove_all_constraints(schema_json)
                schema = json.dumps(schema_json)

        # Find UI schema, if provided (we test if it exists, it's optional)
        #TODO: a namespace could also contain a path to its schema-ui-file?
        ui_schemapath = (
            os.path.dirname(schemapath)
            + '/ui/ui_'
            + os.path.basename(schemapath)
        )

        # Validate the ui_schema if provided
        try:
            ui_obj = session.data_objects.get(ui_schemapath)
            with ui_obj.open('r') as f:
                ui_schema = f.read().decode('UTF-8')
                ui_schema_json = json.loads(ui_schema)
                ui_schema = json.dumps(ui_schema_json)
        except json.JSONDecodeError as e:
            logging.error(f"Invalid UI schema JSON: {ui_schemapath}: {e}")
            return jsonify({
                    'error': f'Invalid UI schema JSON: {ui_schemapath.split('/')[-1]}',
                    'details': str(e)
                }), 400
        # ui schema is optional, so pass if collection or object is not in iRODS
        except CollectionDoesNotExist as e:
            logging.info(f'ui folder does not exist for {ui_schemapath}')
            pass
        except DataObjectDoesNotExist as e:
            logging.info(f'ui json file does not exist for {ui_schemapath}')
            pass

        # We want to control the ui behaviour depending on whether default data is used
        used_default_data = False

        # First check if any data is set
        data = get_json_from_collection(session, values_collection, namespace) or {}
        # If no data is set, try to find default data for this schema
        if not data:
            default_data = {}

            # find default metadata from default values collection,
            # The default values have to be in a namespace on the default_values_collection with intended_use "DATASET_DEFAULTS",
            # and a matching namespace schema. If it doesn't exists we don't have default values.
            if default_values_collection:
                default_values_namespace = next(
                                            (ns for ns in get_all_namespaces(session, default_values_collection)
                                                    if ns.intended_use == "DATASET_DEFAULTS"
                                                    and ns.schemapath == schemapath)
                                            , None)

                # The default values for default metadata is the project metadata. This way users only have to fill in metadata once
                if intended_use == 'DATASET_DEFAULTS':
                    default_values_namespace = next(
                                                (ns for ns in get_all_namespaces(session, default_values_collection)
                                                        if ns.intended_use == "PROJECT"
                                                        and ns.schemapath == schemapath)
                                                , None)
                    
                if default_values_namespace:
                    default_data = get_json_from_collection(session, default_values_collection, default_values_namespace.identifier) or {}

            # Use default data in form
            if default_data:
                data = default_data
                used_default_data = True

    return jsonify({
        'schema': schema,
        'ui_schema': ui_schema,
        'data': json.dumps(data),
        'used_default_data': used_default_data 
    })
